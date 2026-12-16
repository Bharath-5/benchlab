"""CSV output: Metric, Run1..RunN, Avg."""
from __future__ import annotations

import csv
import os
from datetime import datetime
from pathlib import Path

from benchlab.inventory import PROJECT_ROOT

RESULTS_ROOT = Path(os.environ.get("BENCHLAB_RESULTS", PROJECT_ROOT / "results"))


def new_session_dir() -> Path:
    base = RESULTS_ROOT / datetime.now().strftime("%Y%m%d-%H%M%S")
    d, n = base, 1
    while True:
        try:
            d.mkdir(parents=True)
            return d
        except FileExistsError:
            n += 1
            d = base.with_name(f"{base.name}-{n}")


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


def write_summary(session_dir: Path) -> Path | None:
    """Cross-device comparison: one row per (benchmark, metric), one Avg column per host.

    Reads every results/<session>/<host>/<host>_<bench>.csv (whichever process wrote it).
    """
    table: dict[tuple[str, str], dict[str, str]] = {}
    hosts: list[str] = []
    for host_dir in sorted(p for p in session_dir.iterdir() if p.is_dir()):
        host = host_dir.name
        for f in sorted(host_dir.glob(f"{host}_*.csv")):
            bench = f.stem[len(host) + 1:]
            with f.open(newline="") as fh:
                for row in csv.DictReader(fh):
                    table.setdefault((bench, row["Metric"]), {})[host] = row["Avg"]
            if host not in hosts:
                hosts.append(host)
    if not table:
        return None
    out = session_dir / "summary.csv"
    with out.open("w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["Benchmark", "Metric", *hosts])
        for (bench, metric), vals in table.items():
            w.writerow([bench, metric, *(vals.get(h, "") for h in hosts)])
    return out
