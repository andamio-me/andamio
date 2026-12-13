"""El progreso al bajar y subir código (scripts/progress.py) y el turno de los builds (build-app.sh)."""
from __future__ import annotations

import os
import pty
import re
import subprocess
import time
from pathlib import Path

from conftest import ROOT

PROGRESS = ROOT / "scripts" / "progress.py"
BUILD = (ROOT / "scripts" / "build-app.sh").read_text()
APP = (ROOT / "bin" / "andamio-app").read_text()


def on_terminal(script: str, **env: str) -> tuple[int, str]:
    """Corre bash con stderr en una terminal de mentira: (código, lo que se vio)."""
    master, slave = pty.openpty()
    p = subprocess.Popen(["bash", "-c", "set -euo pipefail\n" + script], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=slave, env={**os.environ, "TERM": "xterm", "ANDAMIO_LANG": "es", "INFRA": str(ROOT), **env})
    os.close(slave)
    seen = b""
    while True:
        try:
            data = os.read(master, 65536)
        except OSError:   # Linux: EIO cuando ya nadie tiene el otro lado
            break
        if not data:
            break
        seen += data
    os.close(master)
    return p.wait(), seen.decode(errors="replace")


def test_send_copies_everything_and_is_quiet_without_a_terminal(tmp_path: Path):
    f = tmp_path / "x"
    f.write_bytes(os.urandom(300_000))
    r = subprocess.run([PROGRESS, "send", f], capture_output=True)
    assert r.returncode == 0 and r.stdout == f.read_bytes()
    assert r.stderr == b""


def test_send_shows_the_bar_only_on_a_terminal(tmp_path: Path):
    f = tmp_path / "x"
    f.write_bytes(b"a" * 300_000)
    code, seen = on_terminal(f"'{PROGRESS}' send '{f}' | cat")
    assert code == 0 and "100%" in seen and "293 KB / 293 KB" in seen and "✓ Subido" in seen
    # El panel lee la salida de otra forma: nada de barras.
    assert on_terminal(f"'{PROGRESS}' send '{f}' | cat", ANDAMIO_ASSUME="default") == (0, "")


def test_send_keeps_the_error_of_the_other_side(tmp_path: Path):
    f = tmp_path / "x"
    f.write_bytes(b"a" * 5_000_000)
    code, seen = on_terminal(f"'{PROGRESS}' send '{f}' | (head -c 10 > /dev/null; exit 7)")
    assert code == 7
    assert "Traceback" not in seen and "BrokenPipe" not in seen and "✓" not in seen


def test_git_progress_in_one_line():
    lines = ("Cloning into r...\\nremote: Counting objects:  50% (1/2)\\rremote: Total 9 (delta 1), reused 0\\n"
             "Receiving objects:  45% (4/9), 12.00 MiB | 3.00 MiB/s\\r"
             "Receiving objects: 100% (9/9), 34.00 MiB | 3.00 MiB/s, done.\\nResolving deltas: 100% (1/1), done.\\n")
    code, seen = on_terminal(f"printf '%b' '{lines}' | '{PROGRESS}' git")
    assert code == 0 and "100%  34.00 MiB" in seen and "✓ Descargado · 34.00 MiB" in seen
    assert "Cloning" not in seen and "remote:" not in seen
    assert seen.count("\n") == 1, "solo queda la línea final"


def clone_fn() -> str:
    return re.search(r"(?ms)^clone\(\) \{.*?^\}\n", APP).group(0)


def test_clone_works_and_fails_like_git(make_repo, tmp_path: Path):
    repo = make_repo("origen", {"a.txt": "hola"})
    code, seen = on_terminal(clone_fn() + f"clone 'file://{repo}' '{tmp_path}/r'")
    assert code == 0 and (tmp_path / "r" / "a.txt").read_text() == "hola", seen
    code, seen = on_terminal(clone_fn() + f"clone 'file://{tmp_path}/nada' '{tmp_path}/r2' || exit 9")
    assert code == 9 and "does not" in seen, "el error de git se ve entero"


def test_clone_is_quiet_for_the_panel(make_repo, tmp_path: Path):
    repo = make_repo("origen", {"a.txt": "hola"})
    assert on_terminal(clone_fn() + f"clone 'file://{repo}' '{tmp_path}/r'", ANDAMIO_ASSUME="default") == (0, "")


def turn_script(tmp_path: Path, app: str, body: str) -> str:
    """take_turn y cleanup de verdad, con un docker de mentira que apunta lo que le piden."""
    fns = re.search(r"(?ms)^cleanup\(\) \{.*?^\}\n", BUILD).group(0) + re.search(r"(?ms)^TURN=0\n.*?^\}\n", BUILD).group(0)
    work = tmp_path / "build" / app
    work.mkdir(parents=True, exist_ok=True)
    return (f"set -euo pipefail\nAPP={app} WORK='{work}' SRC=/nada/s SECRETS=/nada/x BUILDER=andamio\n"
            f"L() {{ echo \"$1\"; }}; step() {{ echo \"paso: $1\"; }}; ok() {{ echo listo; }}; fail() {{ echo \"fallo: $1\"; exit 1; }}\n"
            f"docker() {{ echo \"{app} $*\" >> '{tmp_path}/docker'; }}\n" + fns + body)


def test_second_build_waits_for_its_turn(tmp_path: Path):
    first = subprocess.Popen(["bash", "-c", turn_script(tmp_path, "web", f"take_turn; touch '{tmp_path}/dentro'; sleep 1.5; cleanup; sleep 3")])
    while not (tmp_path / "dentro").exists():
        time.sleep(0.02)
    t = time.monotonic()
    r = subprocess.run(["bash", "-c", turn_script(tmp_path, "teams", "take_turn; echo construye; cleanup")], capture_output=True, text=True)
    waited = time.monotonic() - t
    assert r.returncode == 0, r.stderr
    assert r.stdout.split("\n")[:3] == ["paso: En espera de web", "listo", "construye"]
    # Entra cuando el otro suelta el builder, sin esperar a que despliegue.
    assert 1 < waited < 3
    first.wait()


def test_a_build_without_the_turn_never_stops_the_builder(tmp_path: Path):
    # gitleaks frena antes de llegar al builder: apagarlo cortaría el build de otra app.
    subprocess.run(["bash", "-c", turn_script(tmp_path, "api", "cleanup")], check=True)
    assert not (tmp_path / "docker").exists()
    subprocess.run(["bash", "-c", turn_script(tmp_path, "api", "take_turn; cleanup")], check=True)
    assert (tmp_path / "docker").read_text() == "api buildx stop andamio\n"


def test_the_turn_comes_before_touching_the_builder():
    assert BUILD.index("\ntake_turn\n") < BUILD.index("docker buildx rm")
