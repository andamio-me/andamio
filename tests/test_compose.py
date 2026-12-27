"""La plantilla del compose de una app (ansible/templates/app-compose.yaml.j2): varias apps en un
repo tienen cada una su imagen, y una con path: comparte el host de otra en esa ruta."""
from __future__ import annotations

import json
from pathlib import Path

import jinja2
import yaml

TEMPLATE = Path(__file__).resolve().parent.parent / "ansible/templates/app-compose.yaml.j2"
BASE = {"name": "web", "repo": "Yo/Proyecto", "host": "web", "port": 3000, "access": "public",
        "resources": {"mem": "256m", "cpus": 0.5, "pids": 200}}


def render(tls: str | None = None, zone: str | None = None, **app) -> dict:
    env = jinja2.Environment(keep_trailing_newline=True, trim_blocks=True, lstrip_blocks=True)
    env.filters["to_json"] = json.dumps
    extra = {k: v for k, v in (("andamio_tls", tls), ("andamio_domain", zone)) if v}
    out = env.from_string(TEMPLATE.read_text()).render(app={**BASE, **app}, andamio_github_owner="yo", andamio_registry="ghcr.io", **extra)
    return yaml.safe_load(out)


def labels(c: dict) -> list[str]:
    return c["services"]["app"]["labels"]


def test_one_app_per_repo_keeps_its_image_and_rule():
    c = render()
    assert c["services"]["app"]["image"].startswith("ghcr.io/yo/proyecto:")
    assert "traefik.http.routers.web.rule=Host(`web.${DOMAIN}`)" in labels(c)


def test_an_app_in_a_folder_has_its_own_image():
    c = render(name="web-api", dir="backend")
    assert c["services"]["app"]["image"].startswith("ghcr.io/yo/web-api:")


def test_a_path_shares_the_host_under_its_own_router():
    c = render(name="web-api", dir="backend", path="/api")
    assert "traefik.http.routers.web-api.rule=Host(`web.${DOMAIN}`) && PathPrefix(`/api`)" in labels(c)
    apex = render(name="web-api", dir="backend", path="/api", host="@")
    assert "traefik.http.routers.web-api.rule=(Host(`${DOMAIN}`) || Host(`www.${DOMAIN}`)) && PathPrefix(`/api`)" in labels(apex)
    own = render(name="web-api", dir="backend", path="/api", domains=["a.com", "b.com"])
    assert "traefik.http.routers.web-api-own.rule=(Host(`a.com`) || Host(`b.com`)) && PathPrefix(`/api`)" in labels(own)


def test_apex_without_path_keeps_the_same_rule_text():
    """Sin path, el texto de la regla no cambia: un cambio recrearía el contenedor."""
    c = render(host="@", domains=["a.com"])
    assert "traefik.http.routers.web.rule=Host(`${DOMAIN}`) || Host(`www.${DOMAIN}`)" in labels(c)
    assert "traefik.http.routers.web-own.rule=Host(`a.com`)" in labels(c)


def test_http_mode_asks_a_certificate_for_every_extra_domain():
    c = render(host="@", domains=["admin.ejemplo.com"], tls="http", zone="ejemplo.com")
    assert "traefik.http.routers.web-own.rule=Host(`admin.ejemplo.com`)" in labels(c)
    assert "traefik.http.routers.web-own.tls.certresolver=le" in labels(c)
    assert not any("web-sub" in x for x in labels(c))


def test_cloudflare_mode_covers_a_direct_subdomain_with_the_wildcard():
    """admin.<dominio> cae bajo *.<dominio>: su router -own no pide certificado, y el principal no cambia."""
    c = render(host="@", access="vpn", domains=["admin.ejemplo.com"], tls="cloudflare", zone="ejemplo.com")
    assert "traefik.http.routers.web-own.rule=Host(`admin.ejemplo.com`)" in labels(c)
    assert not any("web-own.tls" in x for x in labels(c))
    assert "traefik.http.routers.web.rule=Host(`${DOMAIN}`) || Host(`www.${DOMAIN}`)" in labels(c)
    assert "traefik.http.routers.web-own.service=web" in labels(c)
    assert "traefik.http.routers.web-own.middlewares=vpn-only@file" in labels(c)


def test_cloudflare_mode_keeps_a_certificate_for_foreign_and_nested_domains():
    for d in ("api.suempresa.com", "v2.api.ejemplo.com"):
        c = render(domains=[d], tls="cloudflare", zone="ejemplo.com")
        assert "traefik.http.routers.web-own.tls.certresolver=le" in labels(c), d


def test_cloudflare_mixed_domains_get_separate_routers():
    """Un certificado por router: el de un dominio ajeno que falla no debe tumbar al subdominio del servidor."""
    c = render(domains=["admin.ejemplo.com", "api.suempresa.com"], tls="cloudflare", zone="ejemplo.com")
    assert "traefik.http.routers.web-own.rule=Host(`api.suempresa.com`)" in labels(c)
    assert "traefik.http.routers.web-own.tls.certresolver=le" in labels(c)
    assert "traefik.http.routers.web-sub.rule=Host(`admin.ejemplo.com`)" in labels(c)
    assert not any("web-sub.tls" in x for x in labels(c))
    assert "traefik.http.routers.web-sub.service=web" in labels(c)


def test_a_domain_with_its_own_certificate_gets_a_router_without_resolver():
    c = render(host="@", domains=["admin.ejemplo.com", "api.otra.com"], own_certs=["admin.ejemplo.com"], tls="http", zone="ejemplo.com")
    assert "traefik.http.routers.web-cert.rule=Host(`admin.ejemplo.com`)" in labels(c)
    assert "traefik.http.routers.web-cert.tls=true" in labels(c)
    assert not any("web-cert.tls.certresolver" in x for x in labels(c))
    assert "traefik.http.routers.web-own.rule=Host(`api.otra.com`)" in labels(c)
    assert "traefik.http.routers.web-own.tls.certresolver=le" in labels(c)


def test_when_the_only_extra_domain_has_its_own_certificate_there_is_no_own_router():
    c = render(domains=["admin.ejemplo.com"], own_certs=["admin.ejemplo.com"])
    assert not any("web-own" in x for x in labels(c))
    assert "traefik.http.routers.web.service=web" in labels(c)
    assert "traefik.http.routers.web-cert.service=web" in labels(c)
