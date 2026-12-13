#!/usr/bin/env python3
"""El progreso de una descarga o una subida, en una sola línea de la terminal.

  progress.py send <archivo>    el archivo por stdout, con una barra:  progress.py send x | ssh ...
  git clone --progress ... 2>&1 >/dev/null | progress.py git          resume lo que cuenta git

La barra va por stderr y solo si es una terminal: en un pipe, un log o el panel no se imprime nada
de más. Los errores de git pasan siempre, tal cual.
"""
from __future__ import annotations

import os
import re
import shutil
import sys
import time

ES = os.environ.get("ANDAMIO_LANG", os.environ.get("LANG", "")).startswith("es")
LIVE = sys.stderr.isatty() and os.environ.get("TERM") != "dumb" and os.environ.get("ANDAMIO_ASSUME") != "default"
CHUNK = 64 * 1024
WIDTH = 24
# Receiving objects:  45% (4050/9000), 12.00 MiB | 3.00 MiB/s   (git con LC_ALL=C)
PERCENT = re.compile(r"^(remote: )?([A-Z][a-z ]+):\s+(\d+)% \(\d+/\d+\)(?:, ([\d.]+ \S+)(?: \| ([\d.]+ \S+/s))?)?")


def L(es: str, en: str) -> str:
    return es if ES else en


def size(n: float) -> str:
    for unit in ("B", "KB", "MB"):
        if n < 1024:
            return f"{n:.0f} {unit}" if unit == "B" or n >= 10 else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} GB"


def took(seconds: float) -> str:
    s = int(seconds)
    return f"{s // 60}m {s % 60:02d}s" if s >= 60 else f"{s}s"


def bar(percent: int) -> str:
    full = percent * WIDTH // 100
    return "█" * full + "░" * (WIDTH - full)


class Line:
    """Una línea que se reescribe, como mucho 10 veces por segundo."""

    def __init__(self) -> None:
        self.last = 0.0

    def show(self, text: str, force: bool = False) -> None:
        now = time.monotonic()
        if not LIVE or (not force and now - self.last < 0.1):
            return
        self.last = now
        # Más ancha que la terminal se partiría en dos y ya no se podría reescribir.
        sys.stderr.write("\r\033[K" + text[: shutil.get_terminal_size().columns - 1])
        sys.stderr.flush()

    def done(self, text: str = "") -> None:
        if LIVE:
            sys.stderr.write("\r\033[K" + (text + "\n" if text else ""))
            sys.stderr.flush()


def send(path: str) -> int:
    total = os.path.getsize(path)
    start, sent, line = time.monotonic(), 0, Line()
    try:
        with open(path, "rb") as f:
            while chunk := f.read(CHUNK):
                sys.stdout.buffer.write(chunk)
                sent += len(chunk)
                percent = sent * 100 // max(total, 1)
                rate = sent / max(time.monotonic() - start, 0.001)
                line.show(f"  {bar(percent)} {percent:3d}%  {size(sent)} / {size(total)}  {size(rate)}/s", force=sent == total)
        sys.stdout.buffer.flush()
    except BrokenPipeError:
        # El otro lado cortó: su error (el de ssh) es el que importa. Sin la traza de Python al salir.
        line.done()
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        return 1
    line.done(f"  ✓ {L('Subido', 'Uploaded')} · {size(total)} · {took(time.monotonic() - start)}")
    return 0


def git() -> int:
    start, line, got, pending = time.monotonic(), Line(), "", b""
    while data := os.read(sys.stdin.fileno(), CHUNK):
        *parts, pending = re.split(rb"[\r\n]", pending + data)
        for raw in parts:
            got = git_line(raw.decode(errors="replace"), line) or got
    git_line(pending.decode(errors="replace"), line)
    line.done(f"  ✓ {L('Descargado', 'Downloaded')} · {got} · {took(time.monotonic() - start)}" if got else "")
    return 0


def git_line(text: str, line: Line) -> str:
    """Pinta una línea de git. Devuelve lo descargado hasta ahora, si lo dice."""
    m = PERCENT.match(text)
    if m:
        remote, phase, percent, amount, rate = m.group(1), m.group(2), int(m.group(3)), m.group(4) or "", m.group(5) or ""
        if remote:
            line.show(f"  {L('Preparando la descarga…', 'Preparing the download…')}")
        elif phase == "Receiving objects":
            line.show(f"  {bar(percent)} {percent:3d}%  {amount}{'  ' + rate if rate else ''}", force=percent == 100)
            return amount
        else:
            line.show(f"  {L('Abriendo los archivos…', 'Unpacking the files…')} {percent:3d}%")
    elif text.strip() and not text.startswith(("Cloning into", "remote: ")) and not text.rstrip().endswith("done."):
        line.done()
        print(text, file=sys.stderr, flush=True)   # un aviso o un error: entero
    elif re.match(r"remote: (error|fatal|ERROR|Repository|Invalid|Permission)", text):
        line.done()
        print(text, file=sys.stderr, flush=True)
    return ""


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "send":
        sys.exit(send(sys.argv[2]))
    if sys.argv[1:] == ["git"]:
        sys.exit(git())
    sys.exit(__doc__)
