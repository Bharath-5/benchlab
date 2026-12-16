"""Rebuild CSVs and summary.csv from logs already on the controller - no hardware needed.

Use after fixing a parser or adding metrics:

    python -m benchlab.reparse results/20261216-174527

For every <host>/<benchmark>/run_logs/run<N>/ in the session, the benchmark's current parser is
re-applied and <host>/<host>_<benchmark>.csv is rewritten (the previous one is kept as .csv.bak).
Sessions from before the per-run folders (<host>/run_logs/<benchmark>/run<N>.log) work too.
"""
from __future__ import annotations

import argparse
import re
import shutil
from pathlib import Path

from benchlab import benchmarks
from benchlab.results import write_csv, write_summary


def _run_number(p: Path) -> int:
    return int(re.sub(r"\D", "", p.stem) or 0)


def _runs_for(host_dir: Path, bench_name: str) -> list[Path]:
    """Files to parse, in run order, for both the current and the original layout."""
    bench = benchmarks.get(bench_name)
    current = sorted((host_dir / bench_name / "run_logs").glob("run*/"), key=_run_number)
    if current:
        return [d / bench.result_file for d in current]
    legacy = host_dir / "run_logs" / bench_name
    return sorted(legacy.glob("run*.log"), key=_run_number)


def reparse_session(session: Path) -> list[Path]:
    written = []
    for host_dir in sorted(p for p in session.iterdir() if p.is_dir()):
        host = host_dir.name
        names = {p.name for p in host_dir.iterdir() if (p / "run_logs").is_dir()}
        names |= {p.name for p in (host_dir / "run_logs").glob("*") if p.is_dir()}
        for name in sorted(names):
            if name not in benchmarks.catalogue():
                print(f"skip {host}/{name}: not in the catalogue")
                continue
            bench = benchmarks.get(name)
            files = [f for f in _runs_for(host_dir, name) if f.exists()]
            if not files:
                continue
            runs = [bench.parse(f.read_text(errors="replace")) for f in files]
            out = host_dir / f"{host}_{name}.csv"
            if out.exists():
                shutil.copy2(out, out.with_name(out.name + ".bak"))
            write_csv(out, runs)
            written.append(out)
            print(f"{out}: {len(runs)} runs, {len(set().union(*runs))} metrics")
    if summary := write_summary(session):
        print(f"{summary}: rebuilt")
    return written


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("session", type=Path, help="results/<session> folder")
    args = ap.parse_args(argv)
    if not args.session.is_dir():
        ap.error(f"{args.session} is not a directory")
    reparse_session(args.session)


if __name__ == "__main__":
    main()
