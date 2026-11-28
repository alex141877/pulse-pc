"""Durable coordinator for explicitly enrolled PulsePC programs."""
import json
import re
import sqlite3
import subprocess
import threading
import time
import uuid
from contextlib import closing
from urllib.parse import urlsplit
from urllib.request import Request, HTTPRedirectHandler, build_opener

class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None

def remote(peer, path, data=None):
    token = peer["control"] if data else peer["token"]
    body = None if data is None else json.dumps(data).encode()
    req = Request(peer["url"] + path, data=body, headers={
        "Authorization": "Bearer " + token, "Content-Type": "application/json"})
    with build_opener(NoRedirect()).open(req, timeout=25 if data else 5) as response:
        return json.load(response)

def sample(peer):
    try:
        metrics = remote(peer, "/api/status")
        if abs(time.time() - metrics["updated"]) > 45:
            return None
        programs = remote(peer, "/api/programs")["programs"]
        return (metrics, next((p["state"] for p in programs if p["id"] == peer["program"]), "missing"))
    except (OSError, ValueError, KeyError, TypeError):
        return None

class Coordinator:
    def __init__(self, directory, etc):
        self.path = directory / "coordinator.sqlite3"
        self.etc = etc
        self.lock = threading.RLock()
        self.since = {}
        self.storage = None
        self.storage_time = 0

    def connect(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute("CREATE TABLE IF NOT EXISTS checkpoints (rule INTEGER PRIMARY KEY, job TEXT, completed INTEGER, message TEXT)")
        db.execute("CREATE TABLE IF NOT EXISTS transfers (rule INTEGER PRIMARY KEY, target TEXT, job TEXT)")
        db.execute("CREATE TABLE IF NOT EXISTS rules (id INTEGER PRIMARY KEY, config TEXT, owner TEXT, phase TEXT, message TEXT)")
        return db

    def overview(self):
        with closing(self.connect()) as db:
            rules = []
            for row in db.execute("SELECT * FROM rules ORDER BY id"):
                cfg = json.loads(row["config"])
                checkpoint = db.execute("SELECT completed,message FROM checkpoints WHERE rule=?", (row["id"],)).fetchone()
                rules.append({**dict(row), "checkpoint": dict(checkpoint) if checkpoint else None, "config": {**cfg, "peers": [
                    {k:p[k] for k in ("name","url","program")} for p in cfg["peers"]]}})
            return {"rules": rules, "storage": self.storage}

    def configure(self, data):
        with self.lock, closing(self.connect()) as db, db:
            if data.get("remove") is not None:
                db.execute("DELETE FROM rules WHERE id=?", (int(data["remove"]),))
                db.execute("DELETE FROM checkpoints WHERE rule=?", (int(data["remove"]),))
                db.execute("DELETE FROM transfers WHERE rule=?", (int(data["remove"]),))
                self.since.pop(int(data["remove"]), None)
                return
            peers = data.get("peers")
            name = data.get("name")
            if not isinstance(name,str) or not 1 <= len(name.strip()) <= 80:
                raise ValueError("Nom invalide.")
            if not isinstance(peers,list) or not 2 <= len(peers) <= 16:
                raise ValueError("Choisis au moins deux PC.")
            for p in peers:
                if not isinstance(p,dict) or not all(isinstance(p.get(k),str) and 0 < len(p[k]) <= 1024 for k in ("name","url","program","token","control")):
                    raise ValueError("Appairage incomplet.")
                if not re.fullmatch(r"https://[a-z0-9.-]+\.ts\.net(?::[0-9]{1,5})?",p["url"]) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,39}",p["program"]):
                    raise ValueError("Adresse Tailscale ou programme invalide.")
                if urlsplit(p["url"]).port == 0:
                    raise ValueError("Port HTTPS invalide.")
            if len({p["url"] for p in peers}) != len(peers):
                raise ValueError("Un PC apparaît plusieurs fois.")
            mode, trigger = data.get("mode"), data.get("trigger")
            minutes, threshold = data.get("minutes"), data.get("threshold")
            if mode not in ("priority","free") or trigger not in ("cpu","critical","offline") or type(minutes)!=int or not 1<=minutes<=1440 or type(threshold)!=int or not 1<=threshold<=100:
                raise ValueError("Condition ou délai invalide.")
            used = {(p["url"],p["program"]) for row in db.execute("SELECT config FROM rules") for p in json.loads(row[0])["peers"]}
            if any((p["url"],p["program"]) in used for p in peers):
                raise ValueError("Ce programme participe déjà à une règle.")
            key, age = data.get("backup",""), data.get("maxAge",1440)
            if not isinstance(key,str) or (key and not re.fullmatch(r"[a-z0-9_-]{1,80}",key)) or type(age)!=int or not 1<=age<=10080:
                raise ValueError("Paramètres de sauvegarde invalides.")
            interval = data.get("backupInterval", 0)
            if type(interval) is not int or interval < 0 or interval > age or (interval and not key):
                raise ValueError("L’intervalle de sauvegarde doit être inférieur ou égal à l’âge maximal.")
            if key and any(json.loads(row[0]).get("backup") == key for row in db.execute("SELECT config FROM rules")):
                raise ValueError("Cette sauvegarde est déjà utilisée par une autre règle.")
            cfg = dict(backupInterval=interval, backup=key, maxAge=age, name=name.strip(), peers=peers, minutes=minutes, threshold=threshold, trigger=trigger, mode=mode)
            db.execute("INSERT INTO rules(config,owner,phase,message) VALUES(?,?,?,?)",
                       (json.dumps(cfg),peers[0]["url"],"watch","En attente des mesures."))

    def checkpoint(self, db, row, cfg, source, snapshot):
        key = row["id"]
        previous = db.execute("SELECT * FROM checkpoints WHERE rule=?", (key,)).fetchone()
        now = int(time.time())
        completed = previous["completed"] if previous else None
        job = previous["job"] if previous else None
        if not job and completed and now - completed < cfg["backupInterval"] * 60:
            return
        job = job or uuid.uuid4().hex

        def write(active_job, finished, message):
            with db:
                db.execute("INSERT OR REPLACE INTO checkpoints VALUES(?,?,?,?)", (key,active_job,finished,message))

        write(job, completed, "Sauvegarde périodique en cours.")
        try:
            status = snapshot(source,"checkpoint",job)
        except (OSError, ValueError, KeyError):
            write(job, completed, "Sauvegarde périodique indisponible. Nouvelle tentative prévue.")
            return
        if status == "done":
            write(None, now, "Sauvegarde publiée dans Backblaze.")
        elif status == "failed":
            write(None, completed, "Échec de la sauvegarde. La dernière archive publiée reste disponible.")

    def tick(self, db, row):
        cfg, owner, key = json.loads(row["config"]), row["owner"], row["id"]
        peers = cfg["peers"]
        source = next(p for p in peers if p["url"] == owner)
        obs = sample(source)
        def update(message, phase="watch", host=owner):
            with db:
                db.execute("UPDATE rules SET owner=?,phase=?,message=? WHERE id=?", (host,phase,message,key))
        if row["phase"] == "starting":
            if obs and obs[1] == "on":
                with db:
                    db.execute("UPDATE checkpoints SET job=NULL WHERE rule=?", (key,))
                update("Relais confirmé sur " + source["name"])
            return
        def snapshot(peer,operation,job,check=False):
            return remote(peer,"/api/snapshot",dict(job=job,program=peer["program"],operation=operation,
                          key=cfg["backup"],maxAge=cfg["maxAge"],check=check))["state"]
        if row["phase"] in ("publish","restore"):
            transfer=db.execute("SELECT target,job FROM transfers WHERE rule=?",(key,)).fetchone()
            dest=next(p for p in peers if p["url"]==transfer["target"])
            publishing=row["phase"]=="publish"
            if not publishing:
                target_sample=sample(dest)
                if not target_sample or target_sample[1]!="off":
                    return
            status=snapshot(source if publishing else dest,row["phase"],transfer["job"])
            if status=="failed":
                update("Échec du transfert de fichiers. Vérifie les données et les journaux Debian.","blocked")
            if status!="done": return
            if publishing:
                with db:
                    db.execute("UPDATE transfers SET job=? WHERE rule=?",(uuid.uuid4().hex,key))
                    db.execute("UPDATE rules SET phase='restore', message='Restauration sur le PC de secours.' WHERE id=?",(key,))
                return
            update("Fichiers restaurés. Démarrage en cours.","starting",dest["url"])
            remote(dest,"/api/action",dict(action="program-start",target=dest["program"]))
            return
        now = time.monotonic()
        trigger = cfg["trigger"]
        if obs is None:
            hit = trigger == "offline"
        else:
            m, status = obs
            hit = status == "on" and ((trigger == "critical" and m["status"]["level"] == "red") or
                (trigger == "cpu" and (m["cpu"]["usage"] or 0) >= cfg["threshold"]))
        if row["phase"] == "watch":
            if not hit:
                self.since.pop(key,None)
                if obs and obs[1] == "on" and cfg.get("backupInterval"):
                    self.checkpoint(db,row,cfg,source,snapshot)
                update("Surveillance active." if obs else "Signal indisponible.")
                return
            started, previous = self.since.get(key,(now,now))
            if now - previous > 90:
                started = now
            self.since[key] = (started,now)
            if now - started < cfg["minutes"]*60:
                update("Condition en cours depuis %d s." % (now-started))
                return
        choices = []
        for peer in peers:
            if peer["url"] == owner:
                continue
            result = sample(peer)
            if result and result[1] == "off" and result[0]["status"]["level"] != "red":
                m = result[0]
                choices.append(((m["cpu"]["usage"] or 0) + 100*m["memory"]["used"]/max(1,m["memory"]["total"]),peer))
            elif result and result[1] == "on":
                update("Deux instances détectées. Intervention requise.", "blocked")
                return
        if not choices:
            update("Aucune destination disponible.",row["phase"])
            return
        dest = (min(choices,key=lambda item:item[0]) if cfg["mode"]=="free" else choices[0])[1]
        if cfg.get("backup"):
            snapshot(dest,"restore",uuid.uuid4().hex,True)
            if obs: snapshot(source,"publish",uuid.uuid4().hex,True)
        if obs is None:
            # A timeout never proves that the previous writer has stopped.
            host = urlsplit(owner).hostname
            fence = self.etc / "fence" / host
            if not fence.is_file() or subprocess.run([str(fence)],timeout=30).returncode:
                update("Source injoignable. Attente de confirmation de son arrêt.",row["phase"])
                return
        elif obs[1] == "on":
            update("Arrêt de la source en cours.","stopping")
            remote(source,"/api/action",dict(action="program-stop",target=source["program"]))
            return
        elif obs[1] != "off":
            update("Attente de l’arrêt confirmé de la source.",row["phase"])
            return
        if cfg.get("backup"):
            phase = "publish" if obs else "restore"
            with db:
                db.execute("INSERT OR REPLACE INTO transfers VALUES(?,?,?)",(key,dest["url"],uuid.uuid4().hex))
                db.execute("UPDATE rules SET phase=?,message=? WHERE id=?",(phase,"Transfert de la sauvegarde en cours.",key))
            return
        update("Démarrage envoyé. Attente de confirmation.","starting",dest["url"])
        self.since.pop(key,None)
        remote(dest,"/api/action",dict(action="program-start",target=dest["program"]))

    def run(self):
        while True:
            try:
                if self.path.exists():
                    with closing(self.connect()) as db:
                        for (key,) in db.execute("SELECT id FROM rules").fetchall():
                            with self.lock:
                                row = db.execute("SELECT * FROM rules WHERE id=?",(key,)).fetchone()
                                if row and row["phase"] != "blocked":
                                    try:
                                        self.tick(db,row)
                                    except (OSError,ValueError,KeyError,TypeError,subprocess.SubprocessError):
                                        with db:
                                            db.execute("UPDATE rules SET message=? WHERE id=?",("Opération non confirmée. Vérifie les agents.",key))
                remote_file = self.etc / "b2-remote"
                if remote_file.is_file() and time.monotonic() >= self.storage_time:
                    self.storage_time = time.monotonic()+300
                    self.storage = None
                    report = subprocess.check_output(["/usr/bin/rclone","size","--json","--b2-versions","--config",
                        str(self.etc/"rclone.conf"),"--",remote_file.read_text().strip()],timeout=90)
                    self.storage = {"used":json.loads(report)["bytes"],"capacity":10000000000}
            except (sqlite3.Error,OSError,ValueError,subprocess.SubprocessError):
                pass
            time.sleep(10)
