"""What runs where, and in which order. Pure logic, no pytest and no network.

A *case* is one (host, benchmark) pair. Every host runs the same ordered benchmark list
(its *plan*); a case goes through the steps init -> setup -> execute -> cleanup.
"""
from __future__ import annotations

from dataclasses import dataclass

from benchlab.benchmarks.base import Benchmark
from benchlab.inventory import Host

ORDERS = ("given", "suite")


@dataclass
class Case:
    host: Host
    bench: Benchmark
    host_index: int                  # position of the host in --hosts
    position: int                    # position of the benchmark in this host's plan
    failed_step: str | None = None   # first step that failed; later steps are skipped

    @property
    def id(self) -> str:
        return f"{self.host.hostname}-{self.bench.name}"


def select_hosts(spec: str, inventory: list[Host]) -> list[Host]:
    """`spec` is "all" or a comma list of hostnames; unknown names raise ValueError."""
    if spec == "all":
        return list(inventory)
    names = [n.strip() for n in spec.split(",") if n.strip()]
    by_name = {h.hostname: h for h in inventory}
    missing = [n for n in names if n not in by_name]
    if missing:
        raise ValueError(f"hosts not in the inventory: {', '.join(missing)}")
    return [by_name[n] for n in names]


def plan(benches: list[Benchmark], order: str = "given") -> list[Benchmark]:
    """Run order for one host.

    given: exactly as listed.
    suite: benchmarks of one suite grouped together (stable, by the suite's first
           appearance), so each suite is installed once: A1 B1 A2 -> A1 A2 B1.
    """
    if order == "given":
        return list(benches)
    if order == "suite":
        first: dict[str, int] = {}
        for i, b in enumerate(benches):
            first.setdefault(b.suite, i)
        return sorted(benches, key=lambda b: first[b.suite])
    raise ValueError(f"unknown order {order!r} (expected one of {ORDERS})")


def build_cases(hosts: list[Host], benches_in_plan_order: list[Benchmark]) -> list[Case]:
    return [Case(h, b, hi, bi)
            for hi, h in enumerate(hosts)
            for bi, b in enumerate(benches_in_plan_order)]


def next_in_plan(plan_: list[Benchmark], position: int) -> Benchmark | None:
    return plan_[position + 1] if position + 1 < len(plan_) else None


def should_uninstall(current: Benchmark, next_bench: Benchmark | None) -> bool:
    """Keep the suite installed when the next benchmark on this host uses it too."""
    return next_bench is None or next_bench.suite != current.suite
