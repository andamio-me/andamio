#!/usr/bin/env python3
"""Instala o quita el certificado propio de un dominio en el servidor. Corre con sudo, subido
por `andamio app domain cert` a una carpeta temporal privada. Nunca imprime el certificado ni la llave.

  own-cert.py install <host> <carpeta con cert y key>
  own-cert.py remove <host>

El certificado y la llave quedan en /etc/andamio/tls/own (solo los lee Traefik), con la huella en
el nombre: al renovarlos cambia la ruta y Traefik los recarga sin reiniciar. La configuración de
Traefik (solo rutas, sin secretos) va en stacks/proxy/dynamic/own-cert-<host>.yml.

Si Traefik ya tenía un certificado de Let's Encrypt para ese nombre, hay que olvidarlo: entre
dos para el mismo nombre elige al azar en cada arranque.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

TLS = Path("/etc/andamio/tls/own")
DYNAMIC = Path("/srv/andamio/infra/stacks/proxy/dynamic")
TRAEFIK_UID = 65532
HOST = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,}")


def forget(acme: dict, host: str) -> int:
    """Quita de acme.json (en memoria) los certificados que cubren `host`. Devuelve cuántos.
    Traefik vuelve a pedir los de los demás nombres que compartieran uno de esos."""
    removed = 0
    for resolver in acme.values():
        certs = (resolver or {}).get("Certificates")
        if not certs:
            continue
        keep = [c for c in certs
                if host not in [c.get("domain", {}).get("main", "")] + (c.get("domain", {}).get("sans") or [])]
        removed += len(certs) - len(keep)
        resolver["Certificates"] = keep
    return removed


def dynamic_config(host: str, fingerprint: str) -> str:
    return (f"# Generado por andamio (app domain cert). Certificado propio de {host}.\n"
            "tls:\n  certificates:\n"
            f"    - certFile: /certs/own/{host}-{fingerprint}.pem\n"
            f"      keyFile: /certs/own/{host}-{fingerprint}.key\n")


def private_file(path: Path, data: bytes) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    os.chown(path, TRAEFIK_UID, TRAEFIK_UID)


def old_files(host: str, keep: str = "") -> list[Path]:
    rx = re.compile(re.escape(host) + r"-[0-9a-f]{12}\.(pem|key)")
    return [f for f in TLS.glob("*") if rx.fullmatch(f.name) and (not keep or keep not in f.name)]


def docker(*args: str) -> str:
    return subprocess.run(["docker", *args], check=True, capture_output=True, text=True).stdout.strip()


def purge_acme(host: str) -> None:
    volume = docker("inspect", "traefik", "-f",
                    '{{range .Mounts}}{{if eq .Destination "/acme"}}{{.Source}}{{end}}{{end}}')
    path = Path(volume) / "acme.json"
    if not path.is_file() or not forget(json.loads(path.read_text() or "{}"), host):
        return
    print(f"==> Olvidando el certificado anterior de {host} (Traefik se reinicia unos segundos)")
    docker("stop", "traefik")   # parado: que no reescriba acme.json mientras se edita
    try:
        acme = json.loads(path.read_text())
        forget(acme, host)
        path.write_text(json.dumps(acme, indent=2))   # en su sitio: conserva dueño y modo 600
    finally:
        docker("start", "traefik")


def main(argv: list[str]) -> int:
    if len(argv) < 3 or argv[1] not in ("install", "remove") or not HOST.fullmatch(argv[2]):
        print("uso: own-cert.py install <host> <carpeta> | remove <host>", file=sys.stderr)
        return 2
    action, host = argv[1], argv[2]
    conf = DYNAMIC / f"own-cert-{host}.yml"
    if action == "remove":
        conf.unlink(missing_ok=True)
        for f in old_files(host):
            f.unlink()
        print(f"✓ Certificado propio de {host} quitado")
        return 0
    source = Path(argv[3])
    cert, key = (source / "cert").read_bytes(), (source / "key").read_bytes()
    fingerprint = hashlib.sha256(cert).hexdigest()[:12]
    TLS.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chown(TLS, TRAEFIK_UID, TRAEFIK_UID)
    private_file(TLS / f"{host}-{fingerprint}.pem", cert)
    private_file(TLS / f"{host}-{fingerprint}.key", key)
    conf.write_text(dynamic_config(host, fingerprint))
    owner = DYNAMIC.stat()
    os.chown(conf, owner.st_uid, owner.st_gid)
    conf.chmod(0o644)
    for f in old_files(host, keep=fingerprint):
        f.unlink()
    purge_acme(host)
    print(f"✓ Certificado propio de {host} instalado")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
