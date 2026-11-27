"""El build en el servidor (scripts/build-app.sh) hace los mismos controles que el pipeline.

Lo que puede desalinearse sin que nadie lo note: las versiones fijadas de Trivy y gitleaks. Si
el pipeline sube una y build-app.sh no, un build en el servidor dejaría pasar lo que en Actions
se frena (o al revés).
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = (ROOT / ".github" / "workflows" / "app-build.yml").read_text()
BUILD = (ROOT / "scripts" / "build-app.sh").read_text()
DEPLOY = (ROOT / "scripts" / "deploy-app.sh").read_text()


def pinned(text: str, name: str) -> set[str]:
    return set(re.findall(rf"{name}[:=] *([^\s]+)", text))


def test_same_trivy_as_the_pipeline():
    assert pinned(BUILD, "TRIVY_IMAGE") == pinned(WORKFLOW, "TRIVY_IMAGE")
    assert "@sha256:" in next(iter(pinned(BUILD, "TRIVY_IMAGE"))), "Trivy va fijado por digest"


def test_same_gitleaks_as_the_pipeline():
    for name in ("GITLEAKS_VERSION", "GITLEAKS_SHA256"):
        assert pinned(BUILD, name) == pinned(WORKFLOW, name), name


def test_same_gates_as_the_pipeline():
    # Trivy frena con CRITICAL/HIGH con arreglo, igual que en Actions.
    assert "--severity CRITICAL,HIGH --ignore-unfixed" in BUILD
    assert "--exit-code 1" in BUILD
    # gitleaks revisa todo el historial (git, no solo los archivos).
    assert '"$GL" git --no-banner --redact .' in BUILD


def test_local_build_skips_the_registry_but_checks_the_images():
    # Construida en el servidor: no se baja de GHCR, pero tiene que estar aquí.
    block = DEPLOY.split('if [ "${ANDAMIO_LOCAL_BUILD:-}" = 1 ]; then', 1)[1].split("else for intento", 1)[0]
    assert "docker image inspect" in block and "fail" in block
    assert "ANDAMIO_LOCAL_BUILD=1" in BUILD
