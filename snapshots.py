"""Snapshots for stopped workloads with an administrator-approved data directory."""
import ctypes
import hashlib
import json
import os
import pwd
import re
from datetime import datetime, timezone
import subprocess
import tempfile
import threading

from pathlib import Path

class Snapshots:
    def __init__(self,etc,state,programs):
        self.etc,self.state,self.programs = etc,state,programs
        self.lock = threading.Lock()
        self.jobs = {}
        self.busy = set()

    def request(self,data):
        job,operation,program = [data.get(k) for k in ("job","operation","program")]
        if not isinstance(job,str) or not re.fullmatch(r"[0-9a-f]{32}",job) or operation not in ("publish","restore","checkpoint") or not isinstance(program,str):
            raise ValueError("Demande de sauvegarde invalide.")
        with self.lock:
            if job in self.jobs:
                old = self.jobs[job]
                if old[:2] != (program,operation):
                    raise ValueError("Identifiant de transfert déjà utilisé.")
                return {"state":old[2]}
            checking = data.get("check") is True
            if program in self.busy and not checking:
                return {"state":"busy"}
            try:
                config = json.loads((self.etc/"snapshot-apps.json").read_text())[program]
                directory = Path(config["directory"])
                account = pwd.getpwnam(config["user"])
                key = config["key"]
                bucket = (self.etc/"b2-remote").read_text().strip()
                if not bucket or not (self.etc/"rclone.conf").is_file() or not os.access("/usr/bin/rclone", os.X_OK):
                    raise ValueError()
                if key != data.get("key") or not directory.is_absolute() or directory.resolve() != directory or len(directory.parts)<3 or not directory.is_dir() or not account.pw_uid or directory.stat().st_uid != account.pw_uid or not re.fullmatch(r"[a-z0-9_-]{1,80}",key):
                    raise ValueError()
            except (OSError,KeyError,ValueError,TypeError):
                raise ValueError("Configure le dossier de données et B2 sur ce participant.")
            max_age = data.get("maxAge",1440)
            if type(max_age)!=int or not 1<=max_age<=10080:
                raise ValueError("Âge maximal invalide.")
            command = config.get("checkpoint")
            if operation == "checkpoint" and (
                not isinstance(command, list) or not command or
                not all(isinstance(arg, str) and "\0" not in arg for arg in command) or
                not Path(command[0]).is_absolute() or not os.access(command[0], os.X_OK)
            ):
                raise ValueError("Configure la commande de sauvegarde à chaud sur ce participant.")
            if checking:
                if operation == "restore" and not os.access(directory.parent, os.W_OK):
                    raise ValueError("Le parent du dossier de données est en lecture seule.")
                destination = bucket.partition(":")[2] or bucket
                return {"state":"ready","storage":hashlib.sha256(destination.encode()).hexdigest()}
            self.busy.add(program)
            self.jobs[job]=(program,operation,"pending")
            threading.Thread(target=self.execute,args=(job,operation,program,directory,account,key,bucket,max_age,command),daemon=True).start()
            return {"state":"pending"}

    def execute(self,job,operation,program,directory,account,key,bucket,max_age,command):
        result="failed"
        def stopped():
            return any(p["id"]==program and p["state"]=="off" for p in self.programs.statuses())
        try:
            if operation != "checkpoint" and not stopped():
                raise ValueError()
            remote = bucket+"/pulsepc/"+key+"/latest.tar.gz"
            rclone=["/usr/bin/rclone","--config",str(self.etc/"rclone.conf"),"copyto","--checksum","--"]
            # Run the archive reader/writer under the workload account. The B2 key stays on the agent.
            user_opts=dict(user=account.pw_uid,group=account.pw_gid,extra_groups=[],timeout=7200,check=True)
            with tempfile.TemporaryDirectory(dir=self.state) as temp:
                archive=Path(temp)/"archive"
                if operation == "checkpoint":
                    if not any(p["id"] == program and p["state"] == "on" for p in self.programs.statuses()):
                        raise ValueError()
                    with archive.open("wb") as out:
                        subprocess.run(command,cwd=directory,stdin=subprocess.DEVNULL,stdout=out,**user_opts)
                    subprocess.run(["/usr/bin/tar","-tzf",str(archive)],stdout=subprocess.DEVNULL,check=True,timeout=7200)
                    subprocess.run([*rclone,str(archive),remote],check=True,timeout=7200)
                elif operation=="publish":
                    with archive.open("wb") as out:
                        subprocess.run(["/usr/bin/tar","-czf","-","-C",str(directory),"."],stdout=out,**user_opts)
                    if not stopped(): raise ValueError()
                    subprocess.run([*rclone,str(archive),remote],check=True,timeout=7200)
                else:
                    info=json.loads(subprocess.check_output(["/usr/bin/rclone","--config",str(self.etc/"rclone.conf"),"lsjson","--stat",remote],timeout=60))
                    stamp=datetime.fromisoformat(info["ModTime"].replace("Z","+00:00"))
                    if (datetime.now(timezone.utc)-stamp).total_seconds()>max_age*60:
                        raise ValueError("Sauvegarde trop ancienne.")
                    subprocess.run([*rclone,remote,str(archive)],check=True,timeout=7200)
                    # Directory swap is atomic on Linux. After the swap stage contains the previous data.
                    with tempfile.TemporaryDirectory(dir=directory.parent,prefix=".pulsepc-restore-") as stage:
                        os.chown(stage,account.pw_uid,account.pw_gid)
                        with archive.open("rb") as stream:
                            subprocess.run(["/usr/bin/python3","-I","-c",
                                "import sys,tarfile; t=tarfile.open(fileobj=sys.stdin.buffer,mode='r|gz'); t.extractall(path=sys.argv[1],filter='data')",stage],
                                stdin=stream,**user_opts)
                        if not stopped(): raise ValueError()
                        exchange=ctypes.CDLL(None,use_errno=True).renameat2
                        if exchange(-100,os.fsencode(stage),-100,os.fsencode(directory),2):
                            raise OSError(ctypes.get_errno(),"Échange des répertoires impossible")
            result="done"
        except (OSError,ValueError,KeyError,TypeError,subprocess.SubprocessError,AttributeError):
            pass
        finally:
            with self.lock:
                self.jobs[job]=(program,operation,result)
                self.busy.discard(program)
                if len(self.jobs)>1000:
                    first=next((k for k,v in self.jobs.items() if v[2]!="pending" and k!=job),None)
                    if first: self.jobs.pop(first)
