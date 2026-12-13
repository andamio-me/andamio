#!/usr/bin/env python3
"""Cuenta al dashboard cómo va un build, paso a paso (tabla builds de andamio_dashboard_app).

Lo llama build-app.sh; el dashboard solo lee. Uso, siempre con el archivo donde guarda el avance:

  build-report.py <estado.json> start <app> <sha>
  build-report.py <estado.json> title <mensaje del commit>
  build-report.py <estado.json> plan <paso>...          los que faltan, para enseñarlos de antemano
  build-report.py <estado.json> step <paso> [--wait]    empieza un paso (--wait: en espera de turno)
  build-report.py <estado.json> done [nota]             terminó bien
  build-report.py <estado.json> end success|failed [motivo]   (el detalle del fallo, por stdin)

Nunca frena un build: sin dashboard, sin la tabla o sin base, no hace nada y sale bien.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

INFRA = Path(os.environ.get("ANDAMIO_INFRA", "/srv/andamio/infra"))
ENV_FILE = Path(os.environ.get("ANDAMIO_ENV_FILE", "/etc/andamio/andamio.env"))
KEEP_DAYS = 90
MAX_DETAIL = 3000

# Los valores van como variables de psql (:'x'), que los escapa: el mensaje de un commit es texto ajeno.
UPSERT = """
\\set ON_ERROR_STOP on
SELECT to_regclass('public.builds') IS NULL AS falta \\gset
\\if :falta
\\q
\\endif
INSERT INTO builds (id, app, commit_sha, title, status, steps, plan, reason, detail, started_at, updated_at, finished_at)
VALUES (:'id', :'app', :'sha', :'title', :'status', :'steps'::jsonb, :'plan'::jsonb, NULLIF(:'reason', ''),
        NULLIF(:'detail', ''), :'started'::timestamptz, now(), NULLIF(:'finished', '')::timestamptz)
ON CONFLICT (id) DO UPDATE SET title = EXCLUDED.title, status = EXCLUDED.status, steps = EXCLUDED.steps,
  plan = EXCLUDED.plan, reason = EXCLUDED.reason, detail = EXCLUDED.detail, updated_at = now(),
  finished_at = EXCLUDED.finished_at;
"""
# Uno que quedó a medias (se reinició el servidor): hay un build por app a la vez, así que ya no corre.
ORPHANS = """
UPDATE builds SET status = 'canceled', finished_at = updated_at
WHERE app = :'app' AND id <> :'id' AND status IN ('queued', 'running');
"""
PRUNE = f"DELETE FROM builds WHERE started_at < now() - interval '{KEEP_DAYS} days';\n"


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def env_value(file: Path, key: str) -> str:
    try:
        found = re.findall(rf"^{key}=(.*)$", file.read_text(), re.M)
    except OSError:
        return ""
    return found[-1].strip() if found else ""


def send(state: dict, extra: str = "") -> None:
    dash = env_value(ENV_FILE, "ANDAMIO_DASHBOARD_APP")
    url = env_value(INFRA / "apps" / dash / ".env", "DATABASE_URL") if re.fullmatch(r"[a-z0-9-]+", dash) else ""
    if not url:
        return
    values = {
        "id": state["id"], "app": state["app"], "sha": state["sha"], "title": state["title"], "status": state["status"],
        "steps": json.dumps(state["steps"]), "plan": json.dumps(state["plan"]), "reason": state["reason"],
        "detail": state["detail"], "started": state["started"], "finished": state["finished"],
    }
    args = [x for k, v in values.items() for x in ("-v", f"{k}={v}")]
    subprocess.run(["docker", "exec", "-i", "postgres", "psql", "-X", "-q", *args, url],
                   input=UPSERT + extra, text=True, capture_output=True, timeout=8)


def finish_step(state: dict, status: str, note: str = "") -> None:
    step = state["steps"][-1] if state["steps"] else None
    if step and step["status"] == "running":
        step.update(status=status, finishedAt=now(), **({"note": note[:80]} if note else {}))


def clean(text: str) -> str:
    """Sin colores ni caracteres de control (psql y JSON no admiten el nulo)."""
    text = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", text)
    return re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", "", text)


def run(file: Path, cmd: str, args: list[str]) -> None:
    if cmd == "start":
        state = {"id": str(uuid.uuid4()), "app": args[0], "sha": args[1], "title": "", "status": "running", "steps": [],
                 "plan": [], "reason": "", "detail": "", "started": now(), "finished": ""}
        file.write_text(json.dumps(state))
        send(state, ORPHANS + PRUNE)
        return
    state = json.loads(file.read_text())
    upload = True
    if cmd == "title":
        state["title"] = clean(args[0])[:200]
    elif cmd == "plan":
        state["plan"] = args
        upload = False   # sale con el siguiente paso
    elif cmd == "step":
        state["status"] = "queued" if "--wait" in args else "running"
        state["steps"].append({"name": args[0], "status": "running", "startedAt": now()})
    elif cmd == "done":
        finish_step(state, "ok", args[0] if args else "")
        upload = False   # lo sube el paso que empieza enseguida
    elif cmd == "end":
        finish_step(state, "ok" if args[0] == "success" else "failed")
        state.update(status=args[0], finished=now(), reason=clean(args[1])[:300] if len(args) > 1 else "")
        state["detail"] = clean(sys.stdin.read())[:MAX_DETAIL] if args[0] == "failed" else ""
    else:
        return
    file.write_text(json.dumps(state))
    if upload:
        send(state)


if __name__ == "__main__":
    try:
        run(Path(sys.argv[1]), sys.argv[2], sys.argv[3:])
    except Exception as e:   # noqa: BLE001 — el build manda: aquí nada puede frenarlo
        print(f"build-report: {type(e).__name__}", file=sys.stderr)
    sys.exit(0)
