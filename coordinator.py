"""Durable coordinator for explicitly enrolled PulsePC programs."""
import json
import re
import sqlite3
import subprocess
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from urllib.parse import urlsplit
from urllib.request import Request, HTTPRedirectHandler, build_opener

from cluster import ClusterUnavailable, SharedConnection, configured_cluster


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None

def remote(peer, path, data=None):
    token = peer["control"] if data else peer["token"]
    body = None if data is None else json.dumps(data).encode()
    req = Request(peer["url"] + path, data=body, headers={
        "Authorization": "Bearer " + token, "Content-Type": "application/json"})
    with build_opener(NoRedirect()).open(req, timeout=25 if data and data.get("check") is not True else 5) as response:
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
        self.storage = None
        self.storage_time = 0

    def connect(self):
        return self.schema(sqlite3.connect(self.path, timeout=10))

    @staticmethod
    def schema(db):
        db.row_factory = sqlite3.Row
        db.execute("CREATE TABLE IF NOT EXISTS handoffs (rule INTEGER PRIMARY KEY, former_owner TEXT)")
        db.execute("CREATE TABLE IF NOT EXISTS start_attempts (rule INTEGER PRIMARY KEY, attempted REAL)")
        db.execute("CREATE TABLE IF NOT EXISTS triggers (rule INTEGER PRIMARY KEY, started REAL, observed REAL)")
        db.execute("CREATE TABLE IF NOT EXISTS checkpoints (rule INTEGER PRIMARY KEY, job TEXT, completed INTEGER, message TEXT)")
        db.execute("CREATE TABLE IF NOT EXISTS restore_failures (rule INTEGER, target TEXT, failed REAL, PRIMARY KEY(rule,target))")
        db.execute("CREATE TABLE IF NOT EXISTS transfers (rule INTEGER PRIMARY KEY, target TEXT, job TEXT)")
        db.execute("CREATE TABLE IF NOT EXISTS rules (id INTEGER PRIMARY KEY, config TEXT, owner TEXT, phase TEXT, message TEXT)")
        return db

    @contextmanager
    def database(self, write=False):
        cluster = configured_cluster(self.etc / "cluster.json")
        if cluster is None:
            with closing(self.connect()) as db:
                yield db, None
            return
        if self.path.exists():
            with closing(self.connect()) as local:
                if local.execute("SELECT 1 FROM rules LIMIT 1").fetchone():
                    raise ClusterUnavailable("Des règles locales existent encore. Migre-les avant d’activer le cluster.")
        if write:
            with cluster.writer() as writer:
                with closing(sqlite3.connect(":memory:", factory=SharedConnection)) as db:
                    db.writer = writer
                    state = cluster.read()
                    if state:
                        db.deserialize(state)
                    yield self.schema(db), cluster.identity
        else:
            with closing(sqlite3.connect(":memory:")) as db:
                state = cluster.read()
                if state:
                    db.deserialize(state)
                yield self.schema(db), cluster.identity

    def overview(self):
        with self.database() as (db,cluster):
            rules = []
            for row in db.execute("SELECT * FROM rules ORDER BY id"):
                cfg = json.loads(row["config"])
                checkpoint = db.execute("SELECT completed,message FROM checkpoints WHERE rule=?", (row["id"],)).fetchone()
                rules.append({**dict(row), "checkpoint": dict(checkpoint) if checkpoint else None, "config": {**cfg, "peers": [
                    {k:p[k] for k in ("name","url","program")} for p in cfg["peers"]]}})
            return {"rules": rules, "storage": self.storage, "cluster": cluster}

    def verify_participants(self, cfg):
        def verify(peer):
            obs = sample(peer)
            if not obs:
                return None, "Agent injoignable ou mesures périmées."
            if obs[1] not in ("on", "off"):
                return None, "L’état du programme est inconnu."
            if peer != cfg["peers"][0] and obs[1] != "off":
                return None, "Arrête le programme sur ce PC de secours."
            if not cfg["backup"]:
                return "", None
            operations = ("restore", "checkpoint") if cfg["backupInterval"] else ("restore",)
            storage = None
            for operation in operations:
                try:
                    response = remote(peer,"/api/snapshot",dict(job=uuid.uuid4().hex,check=True,
                                      operation=operation,program=peer["program"],key=cfg["backup"],maxAge=cfg["maxAge"]))
                    if response.get("state") != "ready" or not response.get("storage"):
                        raise ValueError()
                    storage = response["storage"]
                except (OSError,ValueError,KeyError,TypeError):
                    label = "sauvegarde périodique" if operation == "checkpoint" else "restauration"
                    return None, f"Configuration de {label} incomplète. Vérifie B2, le dossier et la version de l’agent."
            return storage, None

        with ThreadPoolExecutor(max_workers=16) as workers:
            results = list(workers.map(verify, cfg["peers"]))
        errors = [peer["name"] + " · " + error for peer,(_,error) in zip(cfg["peers"],results) if error]
        if errors:
            raise ValueError(" | ".join(errors))
        if len({storage for storage,_ in results}) > 1:
            raise ValueError("Les PC ne pointent pas vers le même emplacement de sauvegarde.")

    def configure(self, data, verify=False):
        with self.lock, self.database(write=True) as (db,_), db:
            if data.get("remove") is not None:
                if data.get("check") is True:
                    raise ValueError("Une vérification ne modifie pas les règles.")
                db.execute("DELETE FROM rules WHERE id=?", (int(data["remove"]),))
                db.execute("DELETE FROM checkpoints WHERE rule=?", (int(data["remove"]),))
                db.execute("DELETE FROM restore_failures WHERE rule=?", (int(data["remove"]),))
                db.execute("DELETE FROM transfers WHERE rule=?", (int(data["remove"]),))
                db.execute("DELETE FROM triggers WHERE rule=?", (int(data["remove"]),))
                db.execute("DELETE FROM start_attempts WHERE rule=?", (int(data["remove"]),))
                db.execute("DELETE FROM handoffs WHERE rule=?", (int(data["remove"]),))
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
            conditions = data.get("conditions", [trigger])
            if not isinstance(conditions,list) or len(conditions)>3 or not all(
                isinstance(condition,str) and condition in ("offline","critical","cpu") for condition in conditions
            ) or len(set(conditions)) != len(conditions):
                raise ValueError("Conditions de relais invalides.")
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
            always_on = data.get("alwaysOn", False)
            if type(always_on) is not bool:
                raise ValueError("Mode de disponibilité invalide.")
            cfg = dict(conditions=conditions, alwaysOn=always_on, backupInterval=interval, backup=key, maxAge=age, name=name.strip(), peers=peers, minutes=minutes, threshold=threshold, trigger=trigger, mode=mode)
            if verify:
                self.verify_participants(cfg)
                if data.get("check") is True:
                    return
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
        def command(peer, path, data):
            if isinstance(db, SharedConnection):
                db.assert_current(30)
            return remote(peer,path,data)

        def source_isolated(address, observation):
            if observation is not None:
                return observation[1] == "off"
            fence = self.etc / "fence" / urlsplit(address).hostname
            if not fence.is_file():
                return False
            if isinstance(db, SharedConnection):
                db.assert_current(35)
            return subprocess.run([str(fence)],timeout=30).returncode == 0

        def schedule_start(message, host=owner):
            with db:
                db.execute("DELETE FROM triggers WHERE rule=?", (key,))
                db.execute("DELETE FROM start_attempts WHERE rule=?", (key,))
                if host != owner:
                    db.execute("INSERT OR REPLACE INTO handoffs VALUES(?,?)", (key,owner))
                db.execute("UPDATE rules SET phase='starting',owner=?,message=? WHERE id=?", (host,message,key))

        conditions = cfg.get("conditions", [cfg["trigger"]])
        if row["phase"] == "starting":
            if obs and obs[1] == "on":
                with db:
                    db.execute("UPDATE checkpoints SET job=NULL WHERE rule=?", (key,))
                    db.execute("DELETE FROM restore_failures WHERE rule=?", (key,))
                    db.execute("DELETE FROM transfers WHERE rule=?", (key,))
                    db.execute("DELETE FROM handoffs WHERE rule=?", (key,))
                update("Relais confirmé sur " + source["name"])
            elif obs and obs[1] == "off":
                attempt = db.execute("SELECT attempted FROM start_attempts WHERE rule=?", (key,)).fetchone()
                now = time.time()
                if not attempt or not 0 <= now - attempt["attempted"] < 45:
                    handoff = db.execute("SELECT former_owner FROM handoffs WHERE rule=?", (key,)).fetchone()
                    if handoff:
                        previous = next(p for p in peers if p["url"] == handoff["former_owner"])
                        if not source_isolated(previous["url"],sample(previous)):
                            update("Démarrage en attente de l’isolement de la source.","starting")
                            return
                    with db:
                        db.execute("INSERT OR REPLACE INTO start_attempts VALUES(?,?)", (key,now))
                    command(source,"/api/action",dict(action="program-start",target=source["program"]))
                    update("Démarrage envoyé. Attente de confirmation.","starting")
            elif obs is None and (cfg.get("alwaysOn") or "offline" in conditions):
                handoff = db.execute("SELECT former_owner FROM handoffs WHERE rule=?", (key,)).fetchone()
                if handoff:
                    previous = next(p for p in peers if p["url"] == handoff["former_owner"])
                    if not source_isolated(previous["url"],sample(previous)):
                        update("Les hôtes du relais sont à vérifier.","starting")
                        return
                update("L’hôte attribué est injoignable. Surveillance reprise.")
            return

        def snapshot(peer,operation,job,check=False):
            return command(peer,"/api/snapshot",dict(job=job,program=peer["program"],operation=operation,
                          key=cfg["backup"],maxAge=cfg["maxAge"],check=check))["state"]
        def select_destination():
            cooldown = max(60, cfg["minutes"] * 60)
            recent = {result["target"] for result in db.execute(
                "SELECT target FROM restore_failures WHERE rule=? AND failed>?", (key,time.time()-cooldown))}
            choices = []
            for peer in peers:
                if peer["url"] == owner:
                    continue
                result = sample(peer)
                if result and result[1] == "on":
                    return None, "Deux instances détectées. Vérification nécessaire.", "blocked"
                if not result or result[1] != "off" or result[0]["status"]["level"] == "red" or peer["url"] in recent:
                    continue
                m = result[0]
                choices.append(((m["cpu"]["usage"] or 0) + 100*m["memory"]["used"]/max(1,m["memory"]["total"]),peer))
            if cfg["mode"] == "free":
                choices.sort(key=lambda item:item[0])
            for _,peer in choices:
                try:
                    if not cfg.get("backup") or snapshot(peer,"restore",uuid.uuid4().hex,True) == "ready":
                        return peer, "", ""
                except ClusterUnavailable:
                    raise
                except (OSError,ValueError,KeyError):
                    continue
            return None, "Aucune destination prête. Nouvelle tentative prévue.", row["phase"]

        def retry_restore(dest, reason):
            with db:
                db.execute("INSERT OR REPLACE INTO restore_failures VALUES(?,?,?)", (key,dest["url"],time.time()))
                db.execute("DELETE FROM transfers WHERE rule=?", (key,))
            update(reason, "restore")

        if row["phase"] in ("publish","restore"):
            transfer=db.execute("SELECT target,job FROM transfers WHERE rule=?",(key,)).fetchone()
            if transfer is None:
                dest,message,phase = select_destination()
                if dest is None:
                    update(message,phase)
                    return
                with db:
                    db.execute("INSERT INTO transfers VALUES(?,?,?)",(key,dest["url"],uuid.uuid4().hex))
                update("Restauration prévue sur " + dest["name"],"restore")
                return
            dest=next(p for p in peers if p["url"]==transfer["target"])
            publishing=row["phase"]=="publish"
            if publishing and obs is None:
                update("La source a disparu. Vérification de l’isolement avant de reprendre.")
                return
            if not publishing:
                target_sample=sample(dest)
                if not target_sample:
                    retry_restore(dest, dest["name"] + " est injoignable. Recherche d’un autre PC.")
                    return
                if target_sample[1] == "on":
                    update("La destination exécute déjà l’application. Vérification nécessaire.","blocked")
                    return
                if target_sample[1] != "off":
                    return
            try:
                status=snapshot(source if publishing else dest,row["phase"],transfer["job"])
            except ClusterUnavailable:
                raise
            except (OSError,ValueError,KeyError):
                if publishing:
                    raise
                retry_restore(dest, "La restauration n’est pas joignable sur " + dest["name"] + ".")
                return
            if status=="failed":
                if publishing:
                    update("Échec de la publication. Vérifie la sauvegarde sur la source.","blocked")
                else:
                    retry_restore(dest, "La restauration a échoué sur " + dest["name"] + ". Recherche d’un autre PC.")
            if status!="done": return
            if publishing:
                with db:
                    db.execute("UPDATE transfers SET job=? WHERE rule=?",(uuid.uuid4().hex,key))
                    db.execute("UPDATE rules SET phase='restore', message='Restauration sur le PC de secours.' WHERE id=?",(key,))
                return
            if not source_isolated(owner,obs):
                update("Fichiers restaurés. Démarrage en attente de l’isolement de la source.","restore")
                return
            schedule_start("Fichiers restaurés. Démarrage prévu.",dest["url"])
            return
        now = time.time()
        if obs is None:
            hit = "offline" in conditions or cfg.get("alwaysOn")
        else:
            m, status = obs
            hit = status == "on" and (("critical" in conditions and m["status"]["level"] == "red") or
                ("cpu" in conditions and (m["cpu"]["usage"] or 0) >= cfg["threshold"]))
        if row["phase"] == "watch":
            if not hit:
                with db:
                    db.execute("DELETE FROM triggers WHERE rule=?",(key,))
                if cfg.get("alwaysOn") and obs and obs[1] == "off":
                    for peer in peers:
                        if peer["url"] == owner:
                            continue
                        other = sample(peer)
                        if other and other[1] == "on":
                            update("Une autre instance tourne sur " + peer["name"] + ". Vérifie l’attribution.", "blocked")
                            return
                        if not other or other[1] != "off":
                            update("Démarrage en attente de l’état des autres PC.")
                            return
                    schedule_start("Démarrage prévu sur " + source["name"])
                    return
                if obs and obs[1] == "on" and cfg.get("backupInterval"):
                    self.checkpoint(db,row,cfg,source,snapshot)
                update("Surveillance active." if obs else "Signal indisponible.")
                return
            pending = db.execute("SELECT started,observed FROM triggers WHERE rule=?",(key,)).fetchone()
            started = pending["started"] if pending and 0 <= now - pending["observed"] <= 90 else now
            with db:
                db.execute("INSERT OR REPLACE INTO triggers VALUES(?,?,?)",(key,started,now))
            if now - started < cfg["minutes"]*60:
                update("Condition en cours depuis %d s." % (now-started))
                return
        dest,message,phase = select_destination()
        if dest is None:
            update(message,phase)
            return
        if cfg.get("backup") and obs:
            snapshot(source,"publish",uuid.uuid4().hex,True)
        if obs is None:
            if not source_isolated(owner,obs):
                update("Source injoignable. Attente de confirmation de son arrêt.",row["phase"])
                return
        elif obs[1] == "on":
            update("Arrêt de la source en cours.","stopping")
            command(source,"/api/action",dict(action="program-stop",target=source["program"]))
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
        schedule_start("Démarrage prévu sur " + dest["name"],dest["url"])

    def run(self):
        while True:
            try:
                if self.path.exists() or (self.etc / "cluster.json").exists():
                    with self.database() as (db,_):
                        keys = [key for (key,) in db.execute("SELECT id FROM rules WHERE phase!='blocked'")]
                    for key in keys:
                        try:
                            with self.lock, self.database(write=True) as (db,_):
                                row = db.execute("SELECT * FROM rules WHERE id=?",(key,)).fetchone()
                                if row and row["phase"] != "blocked":
                                    try:
                                        self.tick(db,row)
                                    except ClusterUnavailable:
                                        raise
                                    except (OSError,ValueError,KeyError,TypeError,subprocess.SubprocessError):
                                        with db:
                                            db.execute("UPDATE rules SET message=? WHERE id=?",("Opération non confirmée. Vérifie les agents.",key))
                        except ClusterUnavailable:
                            continue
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
