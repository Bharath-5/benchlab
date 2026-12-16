"""Copy everything a benchmark produced during execution back to the controller.

Per host, under results/<session>/<host>/<benchmark>/:
    run_logs/run<N>/stdout.log   console output of pass N
    run_logs/run<N>/...          any other file the benchmark wrote in its working dir
    artifacts/...                suite-specific paths outside the run dir (Benchmark.artifact_paths)
    system/journal.log           OS logs for the execution window (Worker.system_logs)
    system/kernel.log

Collection is best-effort and runs even when a pass fails, so failures can be diagnosed;
problems are returned as messages instead of raised.
"""
from __future__ import annotations

from pathlib import Path, PurePosixPath, PureWindowsPath

from benchlab.benchmarks.base import Benchmark
from benchlab.remote import Worker


def _basename(w: Worker, remote: str) -> str:
    pure = PureWindowsPath if w.host.os == "windows" else PurePosixPath
    return pure(remote).name or "root"


def collect_execution(w: Worker, bench: Benchmark, bench_dir: Path, since: float) -> list[str]:
    problems: list[str] = []

    try:
        w.fetch_dir(bench.runs_dir(w), bench_dir / "run_logs")
    except Exception as e:  # noqa: BLE001
        problems.append(f"run logs: {e}")

    for remote in bench.artifact_paths(w):
        dest = bench_dir / "artifacts" / _basename(w, remote)
        try:
            if w.is_dir(remote):
                w.fetch_dir(remote, dest)
            else:
                w.get(remote, dest)
        except Exception as e:  # noqa: BLE001
            problems.append(f"artifact {remote}: {e}")

    try:
        sysdir = bench_dir / "system"
        sysdir.mkdir(parents=True, exist_ok=True)
        for name, text in w.system_logs(since).items():
            (sysdir / name).write_text(text)
    except Exception as e:  # noqa: BLE001
        problems.append(f"system logs: {e}")

    return problems
