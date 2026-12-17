"""Machine-readable progress for front-ends such as the GUI.

Off unless the environment variable BENCHLAB_EVENTS names a file. Each event is appended as
one JSON line with a single O_APPEND write, so the pytest-xdist processes of different hosts
can share the file without interleaving lines.

Kinds: session (plan + results dir), step (start/passed/failed/skipped), log (a progress
message, with run/runs while executing), done (exit status + summary.csv).
"""
from __future__ import annotations

import json
import os
import time

EVENTS_ENV = "BENCHLAB_EVENTS"


def enabled() -> bool:
    return bool(os.environ.get(EVENTS_ENV))


def emit(kind: str, **fields) -> None:
    path = os.environ.get(EVENTS_ENV)
    if not path:
        return
    line = json.dumps({"t": round(time.time(), 3), "pid": os.getpid(), "kind": kind,
                       **fields}, default=str) + "\n"
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
    try:
        os.write(fd, line.encode())
    finally:
        os.close(fd)


def read(path: str | os.PathLike, offset: int = 0) -> tuple[list[dict], int]:
    """Complete events after byte `offset`, and the offset to continue from."""
    try:
        with open(path, "rb") as f:
            f.seek(offset)
            data = f.read()
    except FileNotFoundError:
        return [], offset
    end = data.rfind(b"\n") + 1                # a half-written last line waits for next time
    out = [json.loads(line) for line in data[:end].splitlines() if line.strip()]
    return out, offset + end
