"""Results on the controller: per-benchmark CSVs, the cross-device summary, session records.

<host>_<bench>.csv    Metric, Run1..RunN, Avg, Min, Max, StdDev, CV%
summary.csv           Benchmark, Metric, <host>... (Avg per host), device rows first
session.yaml          what the session was asked to run (for --resume and the GUI history)
"""
from __future__ import annotations

import csv
import json
import os
import statistics
from datetime import datetime
from pathlib import Path

import yaml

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


SESSION_FILE = "session.yaml"
DEVICE_FILE = "device.json"
GPU_FILE = "gpu.txt"          # in <host>/<bench>/: the GPU that benchmark used, if it says so
STAT_COLUMNS = ["Avg", "Min", "Max", "StdDev", "CV%"]
NOISY_CV = 3.0          # percent: a metric whose runs spread more than this is flagged
DEVICE_FACTS = ["Model", "OS", "Kernel", "CPU", "GPU", "Driver", "RAM"]


def stats(values: list[float]) -> dict[str, float | None]:
    """Avg, Min, Max, sample StdDev and CV% (StdDev / Avg); spread needs >= 2 values."""
    if not values:
        return dict.fromkeys(STAT_COLUMNS)
    avg = sum(values) / len(values)
    sd = statistics.stdev(values) if len(values) > 1 else None
    cv = (sd / abs(avg) * 100) if sd is not None and avg else None
    r = lambda v: None if v is None else round(v, 3)   # noqa: E731
    return {"Avg": r(avg), "Min": r(min(values)), "Max": r(max(values)), "StdDev": r(sd),
            "CV%": None if cv is None else round(cv, 2)}


def build_rows(runs: list[dict[str, float]]) -> list[list]:
    metrics: list[str] = []
    for r in runs:
        metrics += [m for m in r if m not in metrics]
    rows = []
    for m in metrics:
        vals = [r.get(m) for r in runs]
        st = stats([v for v in vals if v is not None])
        rows.append([m, *("" if v is None else v for v in vals),
                     *("" if st[c] is None else st[c] for c in STAT_COLUMNS)])
    return rows


def write_csv(path: Path, runs: list[dict[str, float]]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["Metric", *(f"Run{i}" for i in range(1, len(runs) + 1)), *STAT_COLUMNS])
        w.writerows(build_rows(runs))
    return path


def noisy_metrics(csv_path: Path, limit: float = NOISY_CV) -> list[tuple[str, float]]:
    """(metric, CV%) for every metric whose runs vary more than `limit` percent."""
    out = []
    with csv_path.open(newline="") as f:
        for row in csv.DictReader(f):
            try:
                cv = float(row.get("CV%") or "")
            except ValueError:
                continue
            if cv > limit:
                out.append((row["Metric"], cv))
    return out


# ------------------------------------------------------------------ session records
def write_session(session_dir: Path, **fields) -> None:
    """Create or update session.yaml (only the controller process writes it)."""
    f = session_dir / SESSION_FILE
    data = read_session(session_dir) or {}
    data.update(fields)
    f.write_text(yaml.safe_dump(data, sort_keys=False))


def read_session(session_dir: Path) -> dict | None:
    f = session_dir / SESSION_FILE
    try:
        return yaml.safe_load(f.read_text()) or {}
    except (OSError, yaml.YAMLError):
        return None


def read_device(host_dir: Path) -> dict[str, str]:
    try:
        return json.loads((host_dir / DEVICE_FILE).read_text())
    except (OSError, ValueError):
        return {}


def read_gpu(session_dir: Path, host: str, bench: str) -> str:
    try:
        return (session_dir / host / bench / GPU_FILE).read_text().strip()
    except OSError:
        return ""


def case_csv(session_dir: Path, host: str, bench: str) -> Path:
    return session_dir / host / f"{host}_{bench}.csv"


def complete_marker(session_dir: Path, host: str, bench: str) -> Path:
    """Written when a case's cleanup has finished after a successful execute."""
    return session_dir / host / bench / ".complete"


def pending_cases(session_dir: Path) -> dict[str, list[str]]:
    """Planned benchmarks per host that have no result yet (what --resume would run)."""
    meta = read_session(session_dir) or {}
    out = {}
    for host, names in (meta.get("plan") or {}).items():
        todo = [b for b in names if not case_csv(session_dir, host, b).exists()]
        if todo:
            out[host] = todo
    return out


def read_case_csv(path: Path) -> dict[str, dict[str, str]]:
    """{metric: row} of one <host>_<bench>.csv."""
    with path.open(newline="") as f:
        return {row["Metric"]: row for row in csv.DictReader(f)}


def host_csvs(session_dir: Path) -> list[tuple[str, str, Path]]:
    """(host, benchmark, csv) for every result in the session."""
    out = []
    for host_dir in sorted(p for p in session_dir.iterdir() if p.is_dir()):
        host = host_dir.name
        for f in sorted(host_dir.glob(f"{host}_*.csv")):
            out.append((host, f.stem[len(host) + 1:], f))
    return out


def summary_rows(session_dir: Path) -> list[list[str]]:
    """Cross-device comparison: header, device rows, then one row per (benchmark, metric)
    with each host's Avg. Empty if the session has no result yet."""
    table: dict[tuple[str, str], dict[str, str]] = {}
    used: dict[str, dict[str, str]] = {}       # benchmark -> host -> GPU
    hosts: list[str] = []
    for host, bench, f in host_csvs(session_dir):
        for metric, row in read_case_csv(f).items():
            table.setdefault((bench, metric), {})[host] = row["Avg"]
        if gpu := read_gpu(session_dir, host, bench):
            used.setdefault(bench, {})[host] = gpu
        if host not in hosts:
            hosts.append(host)
    if not table:
        return []
    devices = {h: read_device(session_dir / h) for h in hosts}
    rows = [["Benchmark", "Metric", *hosts]]
    for fact in DEVICE_FACTS:                  # what each column was measured on
        if any(devices[h].get(fact) for h in hosts):
            rows.append(["device", fact, *(devices[h].get(fact, "") for h in hosts)])
    rows += [["device", f"GPU used by {bench}", *(gpus.get(h, "") for h in hosts)]
             for bench, gpus in used.items()]
    rows += [[bench, metric, *(vals.get(h, "") for h in hosts)]
             for (bench, metric), vals in table.items()]
    return rows


def write_summary(session_dir: Path) -> Path | None:
    """summary.csv (see summary_rows); reads every <host>/<host>_<bench>.csv, whichever
    process wrote it."""
    rows = summary_rows(session_dir)
    if not rows:
        return None
    out = session_dir / "summary.csv"
    with out.open("w", newline="") as fh:
        csv.writer(fh).writerows(rows)
    return out
