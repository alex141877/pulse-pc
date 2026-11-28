"""Configure PulsePC's private B2 bucket from the Debian terminal."""
import getpass
import os
import re
import subprocess
import tempfile
from pathlib import Path

def configure():
    if os.geteuid() != 0:
        raise SystemExit("Lance cet assistant avec sudo.")
    etc = Path("/etc/pulsepc")
    bucket = input("Nom du bucket privé PulsePC : ").strip()
    key_id = input("Application Key ID : ").strip()
    secret = getpass.getpass("Application Key (saisie masquée) : ").strip()
    if not re.fullmatch(r"[a-zA-Z0-9-]{6,63}", bucket) or not all(
            re.fullmatch(r"[A-Za-z0-9+/=_-]+", value) for value in (key_id, secret)):
        raise SystemExit("Nom de bucket ou clé invalide.")
    with tempfile.NamedTemporaryFile(mode="w", dir=etc, delete=False) as config:
        config.write(f"[pulsepc]\ntype = b2\naccount = {key_id}\nkey = {secret}\n")
    path = Path(config.name)
    try:
        remote = "pulsepc:" + bucket
        subprocess.run(["/usr/bin/rclone", "size", "--json", "--config", str(path), remote],
                       check=True, timeout=120, stdout=subprocess.DEVNULL)
        path.replace(etc / "rclone.conf")
        with tempfile.NamedTemporaryFile(mode="w", dir=etc, delete=False) as output:
            output.write(remote)
        Path(output.name).replace(etc / "b2-remote")
        print("Connexion vérifiée. Le coordinateur affichera l’espace utilisé.")
    finally:
        path.unlink(missing_ok=True)

if __name__ == "__main__":
    configure()
