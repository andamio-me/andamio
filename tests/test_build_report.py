"""El avance de los builds para el dashboard (scripts/build-report.py): bien contado y sin frenar nada."""
from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

import pytest

from conftest import ROOT

REPORT = ROOT / "scripts" / "build-report.py"
BUILD = (ROOT / "scripts" / "build-app.sh").read_text()
SHA = "3ce861231390f4c35a7f028ae56bef1b4e3b92fd"


@pytest.fixture
def report(tmp_path: Path):
    """Corre build-report.py con un docker de mentira. .sent: lo que le llegó a psql en cada aviso."""
    (tmp_path / "bin").mkdir()
    fake = tmp_path / "bin" / "docker"
    fake.write_text("#!/usr/bin/env python3\nimport json, sys\n"
                    f"open('{tmp_path}/sent', 'a').write(json.dumps([sys.argv[1:], sys.stdin.read()]) + '\\n')\n")
    fake.chmod(0o755)
    app = tmp_path / "infra" / "apps" / "dashboard"
    app.mkdir(parents=True)
    (app / ".env").write_text("OTRA=x\nDATABASE_URL=postgres://dash:clave@postgres:5432/dash\n")
    (tmp_path / "env").write_text("ANDAMIO_DASHBOARD_APP=dashboard\n")

    def run(*args: str, stdin: str = "", **env: str) -> subprocess.CompletedProcess:
        return subprocess.run([REPORT, tmp_path / "r.json", *args], input=stdin, text=True, capture_output=True,
                              env={"PATH": f"{tmp_path}/bin:{os.environ['PATH']}", "ANDAMIO_INFRA": str(tmp_path / "infra"),
                                   "ANDAMIO_ENV_FILE": str(tmp_path / "env"), **env})

    def sent() -> list[dict]:
        f = tmp_path / "sent"
        out = []
        for line in f.read_text().splitlines() if f.exists() else []:
            argv, sql = json.loads(line)
            out.append({**dict(v.split("=", 1) for k, v in zip(argv, argv[1:]) if k == "-v"), "sql": sql})
        return out

    run.sent = sent
    return run


def test_tells_the_whole_build(report):
    report("start", "web", SHA)
    report("title", "fix: algo")
    report("step", "Código")
    report("plan", "Código", "Tests", "Deploy")
    report("done")
    report("step", "Tests")
    report("done", "12/12")
    report("end", "success")
    last = report.sent()[-1]
    steps = json.loads(last["steps"])
    assert [(s["name"], s["status"], s.get("note")) for s in steps] == [("Código", "ok", None), ("Tests", "ok", "12/12")]
    assert last["status"] == "success" and last["finished"] and last["title"] == "fix: algo"
    assert json.loads(last["plan"]) == ["Código", "Tests", "Deploy"]
    assert len({r["id"] for r in report.sent()}) == 1, "siempre la misma fila"


def test_a_failure_says_which_step_and_why(report):
    report("start", "web", SHA)
    report("step", "Tests")
    report("end", "failed", "los tests fallaron", stdin="\x1b[31m● roto\x1b[0m\x00\n" + "x" * 9000)
    last = report.sent()[-1]
    assert json.loads(last["steps"])[0]["status"] == "failed"
    assert last["reason"] == "los tests fallaron"
    assert last["detail"].startswith("● roto\n") and len(last["detail"]) == 3000


def test_waiting_for_its_turn_is_queued(report):
    report("start", "web", SHA)
    report("step", "En espera de api", "--wait")
    assert report.sent()[-1]["status"] == "queued"
    report("done")
    report("step", "Tests")
    assert report.sent()[-1]["status"] == "running"


def test_the_commit_message_never_goes_into_the_sql(report):
    report("start", "web", SHA)
    report("title", "x'); DROP TABLE builds; --")
    last = report.sent()[-1]
    assert "DROP" not in last["sql"] and ":'title'" in last["sql"]


def test_a_new_build_closes_the_one_left_halfway(report):
    report("start", "web", SHA)
    assert "SET status = 'canceled'" in report.sent()[0]["sql"]


@pytest.mark.parametrize("env", [{"ANDAMIO_ENV_FILE": "/nada"}, {"ANDAMIO_INFRA": "/nada"}, {"PATH": "/usr/bin:/bin"}])
def test_never_fails_a_build(report, env):
    # Sin dashboard, sin su base o sin docker: sale bien igual.
    assert report("start", "web", SHA, **env).returncode == 0
    assert report("step", "Tests", **env).returncode == 0
    assert report("orden-que-no-existe").returncode == 0


def test_build_app_reports_without_waiting_or_breaking():
    fn = re.search(r"(?m)^report\(\) \{.*\}$", BUILD).group(0)
    assert fn.startswith("report() { timeout ") and fn.endswith("|| true; }")
    # Todo final se cuenta: el de un paso, el del deploy y el bueno.
    assert BUILD.count("report end failed") == 2 and BUILD.count("report end success") == 1


def test_the_plan_uses_the_names_of_the_steps():
    # Si un paso cambia de nombre y el plan no, el dashboard lo enseñaría dos veces.
    plan = re.search(r"(?ms)^PLAN=\(.*?^report plan .*?$", BUILD).group(0)
    for name in re.findall(r'"\$\(L "([^"]+)"', plan):
        assert f'step "$(L "{name}"' in BUILD, name
    assert 'step "Tests"' in BUILD and 'step "Deploy"' in BUILD
