#!/usr/bin/env python3
"""Print a PulsePC pairing token locally on the monitored PC."""
import argparse
import base64
import json
import subprocess
from urllib.parse import urlsplit

from agent import ETC, PORT, TOKEN, read


def serve_status():
    result = subprocess.check_output(["tailscale", "serve", "status", "--json"], text=True, timeout=10)
    status = json.loads(result)
    if status is None:
        return {}
    if not isinstance(status, dict):
        raise ValueError("Configuration Tailscale illisible.")
    return status


def served_address(status=None):
    if status is None:
        try:
            status = serve_status()
        except (OSError, subprocess.SubprocessError, ValueError):
            return ""
    if not isinstance(status, dict):
        return ""
    for authority, config in status.get("Web", {}).items():
        url = urlsplit("https://" + authority)
        port = str(url.port or 443)
        if not status.get("TCP", {}).get(port, {}).get("HTTPS"):
            continue
        if status.get("AllowFunnel", {}).get(authority):
            continue
        proxy = config.get("Handlers", {}).get("/", {}).get("Proxy", "")
        upstream = urlsplit(proxy)
        if upstream.hostname in {"localhost", "127.0.0.1"} and upstream.port == PORT:
            return "https://" + (url.hostname if port == "443" else authority)
    return ""


def configure_serve():
    status = serve_status()
    existing = served_address(status)
    if existing:
        return existing

    # Avoid Funnel's public ports and every existing listener or web authority.
    port = 9443
    configs = [status, *status.get("Foreground", {}).values()]
    for config in configs:
        authorities = set(config.get("Web", {})) | set(config.get("AllowFunnel", {}))
        if str(port) in config.get("TCP", {}) or any(
            (urlsplit("https://" + authority).port or 443) == port for authority in authorities
        ):
            raise ValueError("Le port 9443 est déjà utilisé. Choisis un autre port HTTPS privé libre et configure Tailscale Serve explicitement.")
    subprocess.run(["tailscale", "serve", "--bg", f"--https={port}", f"http://127.0.0.1:{PORT}"],
                   check=True, timeout=30, stdout=subprocess.DEVNULL)
    address = served_address()
    if not address:
        raise ValueError("Adresse PulsePC privée introuvable après configuration.")
    return address


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("address", nargs="?", help="Adresse HTTPS privée de PulsePC si la détection échoue")
    parser.add_argument("--read-only", action="store_true", help="Inclure uniquement le suivi")
    parser.add_argument("--configure-serve", action="store_true", help="Configurer PulsePC sur le port privé 9443 s’il est libre")
    args = parser.parse_args()
    if args.configure_serve:
        if args.address or args.read_only:
            parser.error("--configure-serve s’utilise seul.")
        try:
            print(configure_serve())
        except (OSError, subprocess.SubprocessError, ValueError) as error:
            parser.error(str(error))
        return
    url = urlsplit(args.address or served_address())
    if url.scheme != "https" or not url.hostname or url.username or url.password or url.query or url.fragment or url.path not in ("", "/"):
        parser.error("Adresse introuvable. Indique l’adresse HTTPS Tailscale Serve de PulsePC.")
    token = read(TOKEN)
    if not token:
        parser.error("Jeton de suivi introuvable. Exécute cette commande avec sudo.")
    control = "" if args.read_only else read(ETC / "control-token")
    payload = {"url": f"https://{url.netloc}", "token": token, "control": control}
    encoded = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")
    print("ppc1." + encoded)


if __name__ == "__main__":
    main()
