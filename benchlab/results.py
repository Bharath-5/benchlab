"""CSV output: Metric, Run1..RunN, Avg."""
from __future__ import annotations

import csv
from datetime import datetime
from pathlib import Path

from benchlab.inventory import PROJECT_ROOT

RESULTS_ROOT = PROJECT_ROOT / "results"


def new_session_dir() -> Path:
    d = RESULTS_ROOT / datetime.now().strftime("%Y%m%d-%H%M%S")
    d.mkdir(parents=True, exist_ok=True)
    return d


def build_rows(runs: list[dict[str, float]]) -> list[list]:
    metrics: list[str] = []
    for r in runs:
        metrics += [m for m in r if m not in metrics]
    rows = []
    for m in metrics:
        vals = [r.get(m) for r in runs]
        present = [v for v in vals if v is not None]
        avg = round(sum(present) / len(present), 3) if present else None
        rows.append([m, *("" if v is None else v for v in vals), "" if avg is None else avg])
    return rows


def write_csv(path: Path, runs: list[dict[str, float]]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["Metric", *(f"Run{i}" for i in range(1, len(runs) + 1)), "Avg"])
        w.writerows(build_rows(runs))
    return path
