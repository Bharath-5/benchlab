"""Benchmark catalogue. Add new benchmarks to CATALOGUE."""
from __future__ import annotations

from benchlab.benchmarks.base import Benchmark
from benchlab.benchmarks.glmark2 import Glmark2

CATALOGUE: dict[str, Benchmark] = {
    b.name: b
    for b in [
        Glmark2(),
        # Same suite, different workload: shows suite sharing (like Fire Strike -> Night Raid).
        Glmark2("glmark2-shading", scenes=["shading"]),
    ]
}


def get(name: str) -> Benchmark:
    try:
        return CATALOGUE[name]
    except KeyError:
        raise KeyError(f"unknown benchmark {name!r}; known: {', '.join(CATALOGUE)}") from None


def should_uninstall(current: Benchmark, next_bench: Benchmark | None) -> bool:
    """Keep the suite installed if the next benchmark on this host uses it too."""
    return next_bench is None or next_bench.suite != current.suite
