"""Shared PulsePC coordinator state and a short-lived etcd writer lease."""
import base64
from contextlib import contextmanager, suppress
import json
from pathlib import Path
import sqlite3
import ssl
import time
from urllib.parse import urlsplit
from urllib.request import HTTPSHandler, HTTPRedirectHandler, Request, build_opener
import uuid
import zlib


class ClusterUnavailable(OSError):
    pass


def encoded(value):
    return base64.b64encode(value).decode("ascii")


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


class Cluster:
    def __init__(self, config):
        identity = uuid.UUID(config["id"])
        endpoints = config["endpoints"]
        if not isinstance(endpoints, list) or not 1 <= len(endpoints) <= 9:
            raise ValueError("Invalid etcd endpoint list")
        self.endpoints = []
        for endpoint in endpoints:
            url = urlsplit(endpoint)
            if url.scheme != "https" or not url.hostname or url.username or url.password or url.query or url.fragment or url.path not in ("", "/"):
                raise ValueError("Expected an HTTPS etcd endpoint")
            self.endpoints.append(endpoint.rstrip("/"))
        self.identity = str(identity)
        namespace = "/pulsepc/" + self.identity
        self.state_key = encoded((namespace + "/state").encode())
        self.lock_key = encoded((namespace + "/writer").encode())
        tls = ssl.create_default_context(cafile=config["ca"])
        tls.load_cert_chain(config["cert"], config["key"])
        self.opener = build_opener(HTTPSHandler(context=tls), NoRedirect())

    def request(self, route, payload):
        body = json.dumps(payload).encode()
        for endpoint in self.endpoints:
            try:
                request = Request(endpoint + "/v3/" + route, data=body,
                                  headers={"Content-Type": "application/json"})
                with self.opener.open(request, timeout=2) as response:
                    return json.load(response)
            except (OSError, ValueError):
                continue
        raise ClusterUnavailable("Quorum PulsePC indisponible.")

    def txn(self, compare, success=()):
        return self.request("kv/txn", {"compare": [compare], "success": list(success)}).get("succeeded", False)

    def read(self):
        rows = self.request("kv/range", {"key": self.state_key}).get("kvs", [])
        return zlib.decompress(base64.b64decode(rows[0]["value"])) if rows else None

    @contextmanager
    def writer(self):
        token = encoded(uuid.uuid4().bytes)
        writer = Writer(self, token)
        try:
            writer.acquire()
            yield writer
        finally:
            writer.close()


class Writer:
    ttl = 55

    def __init__(self, cluster, token):
        self.cluster = cluster
        self.token = token
        self.lease = None
        self.deadline = 0
        self.owned = {"target": "VALUE", "result": "EQUAL", "key": cluster.lock_key, "value": token}

    def revoke(self, lease):
        if lease:
            with suppress(ClusterUnavailable):
                self.cluster.request("lease/revoke", {"ID": lease})

    def acquire(self):
        started = time.monotonic()
        previous = self.lease
        lease = self.cluster.request("lease/grant", {"TTL": self.ttl})["ID"]
        empty = {"target": "VERSION", "result": "EQUAL", "key": self.cluster.lock_key, "version": "0"}
        put = {"request_put": {"key": self.cluster.lock_key, "value": self.token, "lease": lease}}
        try:
            if not self.cluster.txn(self.owned if previous else empty, [put]):
                raise ClusterUnavailable("Un autre nœud coordonne les transferts. Réessaie.")
        except BaseException:
            self.revoke(lease)
            raise
        self.lease, self.deadline = lease, started + self.ttl
        self.revoke(previous)

    def assert_current(self, window=0):
        if self.deadline - time.monotonic() < window + 3:
            self.acquire()
        elif not self.cluster.txn(self.owned):
            raise ClusterUnavailable("Ce nœud a perdu le droit de coordonner.")
        if self.deadline - time.monotonic() < window:
            raise ClusterUnavailable("Le délai de coordination est insuffisant.")

    def publish(self, db):
        if self.deadline - time.monotonic() < 3:
            self.acquire()
        value = encoded(zlib.compress(db.serialize()))
        put = {"request_put": {"key": self.cluster.state_key, "value": value}}
        if not self.cluster.txn(self.owned, [put]):
            raise ClusterUnavailable("Écriture refusée après la perte du droit de coordonner.")

    def close(self):
        self.revoke(self.lease)


class SharedConnection(sqlite3.Connection):
    def __exit__(self, kind, value, traceback):
        changed = self.in_transaction
        result = super().__exit__(kind, value, traceback)
        if kind is None and changed:
            self.writer.publish(self)
        return result

    def assert_current(self, window):
        self.writer.assert_current(window)


def configured_cluster(path: Path):
    try:
        raw = path.read_text()
    except FileNotFoundError:
        return None
    try:
        return Cluster(json.loads(raw))
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise ClusterUnavailable("Configuration du cluster PulsePC invalide.") from error
