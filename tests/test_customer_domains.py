"""Dominios de clientes (scripts/customer-domains.py, ADR 0040): la app solo aporta nombres, y ante la
duda no se toca lo que ya funciona."""
from __future__ import annotations

import importlib.machinery
import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="module")
def cd():
    loader = importlib.machinery.SourceFileLoader("customer_domains", str(ROOT / "scripts" / "customer-domains.py"))
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader("customer_domains", loader))
    loader.exec_module(mod)
    return mod


def body(*items) -> bytes:
    return json.dumps({"domains": list(items)}).encode()


def test_reads_the_list(cd):
    assert cd.parse(body({"host": "juanperez.com"}, {"host": "www.juanperez.com", "redirect": "juanperez.com"})) == {
        "juanperez.com": None, "www.juanperez.com": "juanperez.com"}
    assert cd.parse(body()) == {}
    assert cd.parse(body({"host": "xn--caf-dma.com"})) == {"xn--caf-dma.com": None}


@pytest.mark.parametrize("bad", [
    b"<html>502</html>", b"[]", b'{"domains": {}}', b'{"error": "x"}',
    body({"host": "a.com`) || PathPrefix(`/"}), body({"host": "{{ .Env }}.com"}), body({"host": "JuanPerez.com"}),
    body({"host": "juanperez"}), body({"host": "10.0.0.1"}), body({"host": "*.juanperez.com"}), body({"host": "a.com\n"}),
    body({"host": 5}), body("a.com"), body({"host": "a.com", "redirect": "https://otro.com"}),
    body({"host": "a.com", "redirect": "a.com"}),
])
def test_anything_odd_changes_nothing(cd, bad):
    with pytest.raises(cd.Skip):
        cd.parse(bad)


def test_your_own_names_are_not_for_customers(cd, tmp_path):
    app = tmp_path / "apps" / "api" / "app.yml"
    app.parent.mkdir(parents=True)
    app.write_text("name: api\ndomains: [API.otro.com]\n")
    domain, hosts = cd.own_hosts(tmp_path, {"ANDAMIO_DOMAIN": "ejemplo.com"})
    for mine in ("ejemplo.com", "dashboard.ejemplo.com", "a.b.ejemplo.com", "api.otro.com"):
        assert not cd.allowed(mine, domain, hosts), mine
    for theirs in ("juanperez.com", "noejemplo.com", "otro.com"):
        assert cd.allowed(theirs, domain, hosts), theirs


def test_dns_has_to_point_only_here(cd, monkeypatch):
    def resolves(*ips):
        monkeypatch.setattr(cd.socket, "getaddrinfo", lambda *a, **k: [(0, 0, 0, "", (ip, 443)) for ip in ips])
        return cd.points_here("juanperez.com", "192.0.2.1")
    assert resolves("192.0.2.1")
    assert not resolves("192.0.2.1", "198.51.100.7")
    assert not resolves("192.0.2.1", "2001:db8::1"), "con AAAA, Let's Encrypt probaría por IPv6"
    monkeypatch.setattr(cd.socket, "getaddrinfo", lambda *a, **k: (_ for _ in ()).throw(OSError()))
    assert not cd.points_here("juanperez.com", "192.0.2.1")


def test_new_ones_enter_a_few_at_a_time_and_only_if_they_point_here(cd):
    wanted = {f"c{i}.com": None for i in range(10)}
    first = cd.decide(wanted, {}, lambda h: True)
    assert len(first) == cd.MAX_NEW
    assert len(cd.decide(wanted, first, lambda h: True)) == 2 * cd.MAX_NEW
    assert cd.decide(wanted, first, lambda h: False) == first, "los que ya estaban no se vuelven a comprobar"


def test_removed_ones_leave_but_not_all_at_once(cd):
    few = {"a.com": None, "b.com": None}
    assert cd.decide({"a.com": None}, few, lambda h: True) == {"a.com": None}
    many = {f"c{i}.com": None for i in range(20)}
    with pytest.raises(cd.Skip, match="no me lo creo"):
        cd.decide({}, many, lambda h: True)
    assert cd.decide({}, many, lambda h: True, accept=True) == {}


def test_a_redirect_needs_its_target(cd):
    wanted = {"a.com": None, "www.a.com": "a.com"}
    assert cd.decide(wanted, {}, lambda h: h == "www.a.com") == {}
    assert cd.decide(wanted, {}, lambda h: True) == wanted


def test_traefik_config(cd):
    import yaml
    out = yaml.safe_load(cd.render("web", "web@docker", {"a.com": None, "www.a.com": "a.com"}))["http"]
    routers = {r["rule"]: r for r in out["routers"].values()}
    assert routers["Host(`a.com`)"] == {"rule": "Host(`a.com`)", "entryPoints": ["websecure"], "service": "web@docker",
                                        "tls": {"certResolver": "le"}}
    www = routers["Host(`www.a.com`)"]
    assert www["service"] == "noop@internal" and www["middlewares"] == list(out["middlewares"])
    redirect = out["middlewares"][www["middlewares"][0]]["redirectRegex"]
    assert redirect["replacement"] == "https://a.com/${1}" and redirect["regex"].startswith("^https?://www\\.a\\.com")
    assert "{{" not in cd.render("web", "web@docker", {"a.com": None}), "Traefik procesa {{ }} en estos archivos"
    assert yaml.safe_load(cd.render("web", "web@docker", {})) == {}


def test_a_failure_keeps_what_was_published(cd, tmp_path, monkeypatch, capsys):
    """El recorrido entero, con la app y Docker de mentira."""
    import yaml
    infra, state = tmp_path / "infra", tmp_path / "state"
    for name, text in (("web", "name: web\nhost: \"@\"\nport: 3000\naccess: public\n"
                                "customer_domains: { from: api, path: /internal/d, token: CD_TOKEN }\n"),
                       ("api", "name: api\nport: 3001\naccess: public\n")):
        (infra / "apps" / name).mkdir(parents=True)
        (infra / "apps" / name / "app.yml").write_text(text)
    (infra / "apps" / "api" / ".env").write_text("CD_TOKEN='secreto'\n")
    env = tmp_path / "andamio.env"
    env.write_text("ANDAMIO_DOMAIN=ejemplo.com\nANDAMIO_SERVER_IP=192.0.2.1\n")
    monkeypatch.setattr(cd, "INFRA", infra)
    monkeypatch.setattr(cd, "STATE", state)
    monkeypatch.setattr(cd, "ENV_FILE", env)
    monkeypatch.setattr(cd, "container_ip", lambda d: "172.18.0.9")
    monkeypatch.setattr(cd, "points_here", lambda h, ip: ip == "192.0.2.1")
    asked = []
    answer = {"body": body({"host": "a.com"}, {"host": "admin.ejemplo.com"})}

    def fetch(url, token):
        asked.append((url, token))
        if isinstance(answer["body"], Exception):
            raise answer["body"]
        return answer["body"]
    monkeypatch.setattr(cd, "fetch", fetch)
    out = infra / "stacks/proxy/dynamic/customer-domains-web.yml"

    assert cd.main([]) == 0
    assert asked == [("http://172.18.0.9:3001/internal/d", "secreto")]
    rules = [r["rule"] for r in yaml.safe_load(out.read_text())["http"]["routers"].values()]
    assert rules == ["Host(`a.com`)"], "el subdominio tuyo no entra"
    before = out.read_text()

    for bad in (cd.Skip("no contesta"), b"<html>"):
        answer["body"] = bad
        assert cd.main([]) == 0
        assert out.read_text() == before
    capsys.readouterr()
    cd.main([])
    assert capsys.readouterr().out == "", "el mismo problema no se repite cada minuto"
    assert "secreto" not in out.read_text()

    (infra / "apps" / "web" / "app.yml").write_text("name: web\naccess: public\n")
    cd.main([])
    assert not out.exists(), "sin customer_domains, fuera sus rutas"


def test_the_timer_is_installed():
    units = (ROOT / "ansible/roles/andamio/defaults/main.yml").read_text()
    assert units.count("andamio-domains.timer") == 2 and "andamio-domains.service" in units
    service = (ROOT / "host/systemd/andamio-domains.service.j2").read_text()
    assert "User={{ andamio_user }}" in service and "scripts/customer-domains.py" in service
