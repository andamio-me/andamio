"""Certificado propio por dominio (scripts/own-cert.py) y el aviso antes de reiniciar Docker."""
from __future__ import annotations

import importlib.machinery
import importlib.util
import json

import pytest
import yaml

from conftest import ROOT


@pytest.fixture(scope="module")
def oc():
    loader = importlib.machinery.SourceFileLoader("own_cert", str(ROOT / "scripts" / "own-cert.py"))
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader("own_cert", loader))
    loader.exec_module(mod)
    return mod


def test_forgets_only_the_certificates_that_cover_the_host(oc):
    acme = {"le": {"Certificates": [
        {"domain": {"main": "admin.ejemplo.com"}},
        {"domain": {"main": "api.otra.com", "sans": ["admin.ejemplo.com"]}},
        {"domain": {"main": "ejemplo.com", "sans": ["www.ejemplo.com"]}}]}, "cf": {"Certificates": None}}
    assert oc.forget(acme, "admin.ejemplo.com") == 2
    assert [c["domain"]["main"] for c in acme["le"]["Certificates"]] == ["ejemplo.com"]
    assert oc.forget(acme, "admin.ejemplo.com") == 0


def test_the_traefik_file_only_has_paths(oc):
    conf = yaml.safe_load(oc.dynamic_config("admin.ejemplo.com", "0123456789ab"))
    assert conf == {"tls": {"certificates": [{"certFile": "/certs/own/admin.ejemplo.com-0123456789ab.pem",
                                              "keyFile": "/certs/own/admin.ejemplo.com-0123456789ab.key"}]}}


@pytest.mark.parametrize("host", ["../etc", "a b.com", "admin.ejemplo.com;id", "Mayus.com"])
def test_rejects_odd_host_names(oc, host):
    assert oc.main(["own-cert.py", "remove", host]) == 2


def test_docker_is_only_announced_when_its_config_changes(andamio):
    wanted = (ROOT / "host" / "docker" / "daemon.json").read_text()
    assert json.loads(wanted)["log-driver"] == "journald"
    assert not andamio.daemon_changes("", wanted), "Docker sin configurar: nada que cortar"
    assert not andamio.daemon_changes(wanted, wanted)
    assert andamio.daemon_changes('{"log-driver": "json-file"}', wanted)
