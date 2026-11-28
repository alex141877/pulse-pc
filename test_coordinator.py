import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import coordinator


class RestoreFailoverTests(unittest.TestCase):
    def test_tries_alternate_and_checks_source_again_before_start(self):
        for failure in ("offline", "failed", "not-configured"):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as tmp:
                self.exercise_failover(Path(tmp), failure)

    def exercise_failover(self, root, failure):
        engine = coordinator.Coordinator(root, root)
        peers = [
            dict(url=f"https://pc{i}.example.ts.net:9443", name=f"PC{i}", program="dayz",
                 token="monitor", control="control")
            for i in range(3)
        ]
        engine.configure(dict(name="DayZ", peers=peers, minutes=1, threshold=100,
                              trigger="offline", mode="priority", backup="dayz", backupInterval=5, alwaysOn=True))
        states = ["on", "off", "off"]
        events = []
        fence = root / "fence"
        fence.mkdir()
        (fence / "pc0.example.ts.net").touch()
        isolated = True

        def sample(peer):
            state = states[peers.index(peer)]
            if state is None:
                return None
            return dict(cpu=dict(usage=1), memory=dict(used=1, total=2), status=dict(level="green")), state

        def remote(peer, path, payload):
            index = peers.index(peer)
            if payload.get("check"):
                if index == 1 and failure == "not-configured":
                    raise ValueError("Snapshot configuration missing")
                return {"state": "ready"}
            if path == "/api/action":
                self.assertEqual(index, 2)
                self.assertIn((2, "restore"), events)
                events.append((index, payload["action"]))
                states[index] = "on"
                return {"ok": True}
            events.append((index, payload["operation"]))
            return {"state": "failed" if index == 1 and failure == "failed" else "done"}

        def verify_fence(*args, **kwargs):
            return SimpleNamespace(returncode=0 if isolated else 1)

        with (
            engine.database(write=True) as (db, _),
            patch.object(coordinator, "sample", sample),
            patch.object(coordinator, "remote", remote),
            patch.object(coordinator.subprocess, "run", side_effect=verify_fence),
        ):
            def tick():
                engine.tick(db, db.execute("SELECT * FROM rules").fetchone())

            tick()
            self.assertIn((0, "checkpoint"), events)
            states[0] = None
            tick()
            with db:
                db.execute("UPDATE triggers SET started=started-61")
            tick()
            if failure == "offline":
                states[1] = None
            for _ in range(4):
                tick()
                if db.execute("SELECT phase FROM rules").fetchone()[0] == "starting":
                    break
            self.assertEqual(db.execute("SELECT phase FROM rules").fetchone()[0], "starting")
            self.assertEqual(events[-1], (2, "restore"))
            isolated = False
            tick()
            self.assertEqual(states[2], "off")
            isolated = True
            tick()
            tick()
            self.assertEqual(events[-1], (2, "program-start"))
            rule = engine.overview()["rules"][0]
            self.assertEqual(rule["phase"], "watch")
            self.assertEqual(rule["owner"], peers[2]["url"])


if __name__ == "__main__":
    unittest.main()
