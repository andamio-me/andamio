#!/usr/bin/env python3
"""Dominios de clientes: los que conectan los usuarios de una app (juanperez.com), con su HTTPS.

Lo corre andamio-domains.timer cada minuto. Para cada app con customer_domains en su app.yml:

  customer_domains:
    from: mi-api                     # la app que sabe qué dominios hay
    path: /internal/custom-domains   # dónde los lista
    token: CUSTOM_DOMAINS_TOKEN      # la variable de esa app con la que se le pregunta (Bearer)

 1. Le pide la lista a esa app, directo a su contenedor (no sale a Internet):
      {"domains": [{"host": "juanperez.com"}, {"host": "www.juanperez.com", "redirect": "juanperez.com"}]}
 2. La revisa. La app solo aporta nombres: no puede tocar otra cosa de Traefik. Un dominio nuevo
    entra cuando su DNS ya apunta a este servidor (si no, Let's Encrypt fallaría y limita los fallos).
 3. Escribe stacks/proxy/dynamic/customer-domains-<app>.yml. Traefik lo recarga solo y pide los
    certificados (HTTP-01).

Ante la duda, no toca nada: si la app no contesta, contesta algo raro o de golpe faltan más de la
mitad de los dominios, se queda la lista anterior. Si esa baja es de verdad:
  customer-domains.py --accept <app>
"""
from __future__ import annotations

import hashlib
import json
import os
import random
import re
import socket
import subprocess
import sys
import urllib.request
from pathlib import Path

INFRA = Path(os.environ.get("ANDAMIO_INFRA", "/srv/andamio/infra"))
STATE = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "andamio-domains"
ENV_FILE = Path("/etc/andamio/andamio.env")
HOST = re.compile(r"(?=.{4,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{0,61}[a-z0-9]")
APP = re.compile(r"[a-z0-9-]+")
MAX_BODY = 5_000_000
MAX_DOMAINS = 5_000
MAX_NEW = 2        # por minuto: Let's Encrypt da 300 certificados cada 3 horas por cuenta
MAX_CHECKS = 40    # consultas de DNS por vuelta
DROP_GUARD = 10    # desde cuántos dominios se desconfía de una baja de más de la mitad


class Skip(Exception):
    """Esta vuelta no se toca nada de esta app."""


def read_env(path: Path) -> dict[str, str]:
    try:
        lines = path.read_text().splitlines()
    except OSError:
        return {}
    return {k: v.strip().strip("\"'") for k, sep, v in (line.partition("=") for line in lines) if sep and not k.startswith("#")}


def parse(body: bytes) -> dict[str, str | None]:
    """La lista de la app: {dominio: a cuál redirige, o None}. Un error en uno invalida todo."""
    try:
        items = json.loads(body)["domains"]
    except (ValueError, KeyError, TypeError) as e:
        raise Skip('la respuesta no es {"domains": [...]}') from e
    if not isinstance(items, list) or len(items) > MAX_DOMAINS:
        raise Skip(f"la lista no vale (¿más de {MAX_DOMAINS} dominios?)")
    out: dict[str, str | None] = {}
    for item in items:
        host, to = (item.get("host"), item.get("redirect")) if isinstance(item, dict) else (None, None)
        if not isinstance(host, str) or not HOST.fullmatch(host):
            raise Skip(f"un dominio no vale: {str(host)[:80]!r}")
        if to is not None and (not isinstance(to, str) or not HOST.fullmatch(to) or to == host):
            raise Skip(f"{host} redirige a algo que no vale: {str(to)[:80]!r}")
        out.setdefault(host, to)
    return out


def own_hosts(infra: Path, env: dict[str, str]) -> tuple[str, set[str]]:
    """Lo que un cliente no puede pedir: tu dominio con sus subdominios y los de tus otras apps."""
    import yaml
    hosts: set[str] = set()
    for f in (infra / "apps").glob("*/app.yml"):
        hosts |= {str(d).lower() for d in (yaml.safe_load(f.read_text()) or {}).get("domains") or []}
    return env.get("ANDAMIO_DOMAIN", "").lower(), hosts


def allowed(host: str, domain: str, hosts: set[str]) -> bool:
    return host not in hosts and not (domain and (host == domain or host.endswith("." + domain)))


def points_here(host: str, ip: str) -> bool:
    """Solo a este servidor, y sin IPv6: Let's Encrypt prueba primero el AAAA, y aquí no se atiende."""
    try:
        found = {info[4][0] for info in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)}
    except OSError:
        return False
    return found == {ip}


def decide(wanted: dict[str, str | None], current: dict[str, str | None], check, accept: bool = False) -> dict[str, str | None]:
    """La lista que queda: los que ya estaban y siguen, más unos pocos nuevos que pasen `check`."""
    keep = {h: wanted[h] for h in current if h in wanted}
    if len(current) >= DROP_GUARD and len(keep) < len(current) / 2 and not accept:
        raise Skip(f"de {len(current)} dominios quedarían {len(keep)}: no me lo creo. Si es verdad: customer-domains.py --accept <app>")
    new = [h for h in wanted if h not in current]
    random.shuffle(new)   # uno que nunca pasa no deja a los demás sin turno
    added = 0
    for host in new[:MAX_CHECKS]:
        if added >= MAX_NEW:
            break
        if check(host):
            keep[host] = wanted[host]
            added += 1
    # Una redirección a un dominio que no está acabaría en un 404 (o en otro sitio).
    return {h: to for h, to in sorted(keep.items()) if to is None or to in keep}


def render(app: str, service: str, domains: dict[str, str | None]) -> str:
    """La configuración de Traefik. JSON, que también es YAML: sin comillas ni sangrías que escapar."""
    routers, middlewares = {}, {}
    for host, to in domains.items():
        name = f"customer-{app}-{hashlib.sha256(host.encode()).hexdigest()[:16]}"
        router = {"rule": f"Host(`{host}`)", "entryPoints": ["websecure"], "service": service, "tls": {"certResolver": "le"}}
        if to:
            middlewares[name] = {"redirectRegex": {
                "regex": f"^https?://{re.escape(host)}(?::[0-9]+)?/(.*)", "replacement": f"https://{to}/${{1}}", "permanent": True}}
            router |= {"service": "noop@internal", "middlewares": [name]}
        routers[name] = router
    http = {"routers": routers} | ({"middlewares": middlewares} if middlewares else {})
    body = json.dumps({"http": http} if routers else {}, indent=1)
    return f"# GENERADO por scripts/customer-domains.py (app {app}). No editar a mano.\n{body}\n"


def write(path: Path, text: str) -> bool:
    if path.exists() and path.read_text() == text:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")   # Traefik solo lee .yml: nunca ve el archivo a medias
    tmp.write_text(text)
    tmp.chmod(0o644)
    tmp.replace(path)
    return True


def docker(*args: str, cwd: Path | None = None) -> str:
    r = subprocess.run(["docker", *args], cwd=cwd, capture_output=True, text=True, timeout=30)
    return r.stdout.strip() if r.returncode == 0 else ""


def container_ip(app_dir: Path) -> str | None:
    """La IP de un contenedor sano de la app en la red proxy (durante un deploy puede haber dos)."""
    fmt = '{{if .State.Health}}{{.State.Health.Status}}{{else}}healthy{{end}} {{with index .NetworkSettings.Networks "proxy"}}{{.IPAddress}}{{end}}'
    for cid in docker("compose", "ps", "-q", "app", cwd=app_dir).split():
        status, _, ip = docker("inspect", "-f", fmt, cid).partition(" ")
        if status == "healthy" and ip:
            return ip
    return None


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def fetch(url: str, token: str) -> bytes:
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}", "Accept": "application/json"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect)
    try:
        with opener.open(req, timeout=20) as r:
            body = r.read(MAX_BODY + 1)
    except OSError as e:
        raise Skip(f"no pude leer la lista ({e})") from e
    if len(body) > MAX_BODY:
        raise Skip("la lista es demasiado grande")
    return body


def notify(text: str) -> None:
    env = read_env(Path("/etc/andamio/telegram.env"))
    if env:
        subprocess.run([str(INFRA / "scripts" / "telegram-send.sh")], input=text, text=True, env={**os.environ, **env},
                       capture_output=True, timeout=30)


def run_app(app: str, spec: dict, conf: dict, env: dict[str, str], accept: bool) -> None:
    source, path, var = (str(spec.get(k) or "") for k in ("from", "path", "token"))
    if not APP.fullmatch(source) or not re.fullmatch(r"/[A-Za-z0-9._/-]+", path) or not re.fullmatch(r"[A-Z][A-Z0-9_]*", var):
        raise Skip("customer_domains necesita from, path y token (ver la guía)")
    if conf.get("access", "vpn") != "public":
        raise Skip("la app es solo para la VPN: sus dominios de clientes no abrirían")
    token = read_env(INFRA / "apps" / source / ".env").get(var)
    if not token:
        raise Skip(f"falta la variable {var} en {source}: andamio app secret set {source} {var}")
    if not container_ip(INFRA / "apps" / app):
        raise Skip("la app no está corriendo todavía")
    ip = container_ip(INFRA / "apps" / source)
    if not ip:
        raise Skip(f"{source} no está corriendo (o no está sana)")
    import yaml
    port = int((yaml.safe_load((INFRA / "apps" / source / "app.yml").read_text()) or {}).get("port") or 3000)

    domain, hosts = own_hosts(INFRA, env)
    wanted = parse(fetch(f"http://{ip}:{port}{path}", token))
    for host in [h for h in wanted if not allowed(h, domain, hosts)]:
        print(f"! {app}: {host} es tuyo, no de un cliente: lo ignoro")
        del wanted[host]

    state = STATE / f"{app}.json"
    current = json.loads(state.read_text()) if state.exists() else {}
    server = env.get("ANDAMIO_SERVER_IP", "")
    final = decide(wanted, current, lambda h: points_here(h, server), accept)

    # El mismo servicio de Traefik que usa la app (ver app-compose.yaml.j2).
    host = str(conf.get("host") or app)
    service = app if host == "@" or conf.get("path") else host
    changed = write(INFRA / "stacks/proxy/dynamic" / f"customer-domains-{app}.yml", render(app, f"{service}@docker", final))
    write(state, json.dumps(final, indent=1) + "\n")
    if changed:
        plus, minus = sorted(final.keys() - current.keys()), sorted(current.keys() - final.keys())
        print(f"{app}: {len(final)} dominios de clientes" + "".join(f" +{h}" for h in plus) + "".join(f" -{h}" for h in minus))


def main(argv: list[str]) -> int:
    import yaml
    accept = argv[1] if len(argv) == 2 and argv[0] == "--accept" else ""
    if argv and not accept:
        print(__doc__)
        return 2
    env = read_env(ENV_FILE)
    active = set()
    for f in sorted((INFRA / "apps").glob("*/app.yml")):
        app = f.parent.name
        conf = yaml.safe_load(f.read_text()) or {}
        spec = conf.get("customer_domains")
        if not isinstance(spec, dict) or not APP.fullmatch(app):
            continue
        active.add(app)
        warned = STATE / f"{app}.warned"
        try:
            run_app(app, spec, conf, env, accept == app)
            warned.unlink(missing_ok=True)
        except (OSError, ValueError, subprocess.SubprocessError) as e:
            print(f"✗ {app}: {type(e).__name__}: {e}")   # el resto de las apps sigue
        except Skip as e:
            # El motivo, una vez y no cada minuto. Lo publicado sigue como estaba.
            if not warned.exists() or warned.read_text() != str(e):
                print(f"! {app}: {e}")
                write(warned, str(e))
                if "no me lo creo" in str(e):
                    notify(f"⚠ Dominios de clientes de {app}: {e}")
    # Apps que ya no los tienen (o que ya no existen): fuera sus rutas.
    for f in (INFRA / "stacks/proxy/dynamic").glob("customer-domains-*.yml"):
        app = f.stem.removeprefix("customer-domains-")
        if app not in active:
            f.unlink()
            (STATE / f"{app}.json").unlink(missing_ok=True)
            print(f"{app}: sin dominios de clientes")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
