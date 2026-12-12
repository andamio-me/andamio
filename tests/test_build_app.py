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


AUTOBUILD = ROOT / "scripts" / "autobuild.sh"


def touches(files: list[str], dir: str, context: str, *watch: str) -> bool:
    """La regla de autobuild.sh: ¿estos archivos cambiados tocan la app?"""
    import subprocess
    text = AUTOBUILD.read_text()
    fn = re.search(r"(?ms)^ROOT_FILES=.*?\n.*?^touches\(\) \{.*?^\}\n", text).group(0)
    r = subprocess.run(["bash", "-c", fn + 'touches "$@"', "touches", dir, context, *watch],
                       input="\n".join(files) + "\n", text=True)
    return r.returncode == 0


def test_autobuild_deploys_only_what_touches_the_app():
    # Una app del repo entero: cualquier cambio.
    assert touches(["README.md"], ".", ".")
    # Una de varias (dir: apps/api): su carpeta, sí; la de otra app, no.
    assert touches(["apps/api/src/main.ts"], "apps/api", ".")
    assert not touches(["apps/web/page.tsx"], "apps/api", ".")
    assert not touches(["apps/apiextra/x.ts"], "apps/api", "."), "apps/api no es prefijo de apps/apiextra"
    # watch: lo compartido (packages/) también la despliega.
    assert touches(["packages/ui/x.ts"], "apps/api", ".", "packages/")
    # Construida desde la raíz: una dependencia de la raíz también; desde su carpeta, no.
    assert touches(["pnpm-lock.yaml"], "apps/api", ".")
    assert not touches(["pnpm-lock.yaml"], "apps/api", "apps/api")


def test_autobuild_never_pipes_git_into_touches():
    """touches() contesta sin leer toda la lista. Con un pipe, git moría por SIGPIPE y, con pipefail,
    la respuesta "sí" se leía como "no": un push sin desplegar y sin aviso (2026-12-12)."""
    import subprocess
    text = AUTOBUILD.read_text()
    fn = re.search(r"(?ms)^ROOT_FILES=.*?\n.*?^touches\(\) \{.*?^\}\n", text).group(0)
    cond = re.search(r"(?m)^ *if (.*touches .*); then$", text).group(1)
    # Un git de mentira que escribe después de que touches ya contestó: el peor caso, siempre.
    script = ("set -euo pipefail\n" + fn + "git() { sleep 0.3; seq 200000; }\n"
              "changed=$(git); mirror=m seen=a head=b dir=. context=. watch=\n"
              f"if {cond}; then echo no; else echo si; fi\n")
    r = subprocess.run(["bash", "-c", script], capture_output=True, text=True)
    assert r.stdout.strip() == "si", r.stderr


def test_deploy_never_skips_migrations_by_a_broken_pipe():
    # Lo mismo en deploy-app.sh: "docker ... | grep -q" con pipefail podía saltarse las migraciones.
    assert not re.search(r"docker compose config --(profiles|services) *\| *grep", DEPLOY)


def test_autobuild_root_files_are_the_workflows():
    # Los mismos manifiestos de la raíz que dispara el workflow de Actions (forge ci-snippet).
    forge = (ROOT / "bin" / "forge").read_text()
    in_forge = re.search(r'root = \[(.*?)\] if context', forge, re.S).group(1)
    in_forge = set(re.findall(r'"([^"]+)"', in_forge))
    in_auto = set(re.search(r'^ROOT_FILES="([^"]+)"', AUTOBUILD.read_text(), re.M).group(1).split())
    assert in_auto == in_forge


def test_autobuild_never_exports_the_app_key():
    # Exportada, la llave de la app la heredaba build-app.sh y su "git pull" de /srv/andamio/infra
    # fallaba con "Repository not found" (esa llave solo abre el repo de la app).
    text = AUTOBUILD.read_text()
    assert not re.search(r"^\s*export GIT_SSH_COMMAND", text, re.M)
    assert text.count("GIT_SSH_COMMAND=$ssh_app") == 2, "solo en ls-remote y fetch"


def test_autobuild_service_does_not_kill_the_build():
    # oneshot: systemd mata lo que quede al terminar, así que el build va en primer plano.
    assert "build-app.sh\" --foreground" in AUTOBUILD.read_text()
    unit = (ROOT / "host" / "systemd" / "andamio-autobuild.service.j2").read_text()
    assert "Type=oneshot" in unit and "User={{ andamio_user }}" in unit


def test_build_has_a_fixed_umask():
    # Los permisos del clon son parte de la clave de caché de COPY: a mano (ssh, 002) y por push
    # (systemd, 022) tienen que dar los mismos, o cada uno invalida la caché del otro.
    assert re.search(r"^umask 022$", BUILD, re.M)


def test_build_passes_the_day_to_refresh_os_patches():
    # Con ARG BUILD_DAY antes del apt-get upgrade, la capa se rehace cada día y no queda
    # un upgrade viejo en caché que Trivy frena.
    assert '--build-arg "BUILD_DAY=$(date -u +%F)"' in BUILD


def test_local_build_skips_the_registry_but_checks_the_images():
    # Construida en el servidor: no se baja de GHCR, pero tiene que estar aquí.
    block = DEPLOY.split('if [ "${ANDAMIO_LOCAL_BUILD:-}" = 1 ]; then', 1)[1].split("else for intento", 1)[0]
    assert "docker image inspect" in block and "fail" in block
    assert "ANDAMIO_LOCAL_BUILD=1" in BUILD
