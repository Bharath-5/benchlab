"""What runs where, and in which order. Pure logic, no pytest and no network.

A *case* is one (host, benchmark) pair. Each host runs an ordered benchmark list (its
*plan*): the same list for every host (--hosts/--benchmarks), or one list per host from a
plan file (--plan, written by hand or by the GUI). A case goes through the steps
init -> setup -> execute -> cleanup.

Plan file (YAML; hosts run in parallel, each host's list in order):

    hosts:
      rpi:  [glmark2, glmark2-shading]
      win1: [winsat]
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import yaml

from benchlab.benchmarks.base import Benchmark
from benchlab.inventory import Host

ORDERS = ("given", "suite")


@dataclass
class Case:
    host: Host
    bench: Benchmark
    host_index: int                  # position of the host in --hosts
    position: int                    # position of the benchmark in this host's plan
    next_bench: Benchmark | None = None  # what this host runs next (decides the uninstall)
    failed_step: str | None = None   # first step that failed; later steps are skipped
    resume: str | None = None        # --resume: "done" (skip it) or "cleanup" (only clean up)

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


HostPlan = tuple[Host, list[Benchmark]]


def build_cases(host_plans: list[HostPlan]) -> list[Case]:
    return [Case(h, b, hi, bi, next_in_plan(plan_, bi))
            for hi, (h, plan_) in enumerate(host_plans)
            for bi, b in enumerate(plan_)]


def same_plan(hosts: list[Host], benches: list[Benchmark]) -> list[HostPlan]:
    return [(h, list(benches)) for h in hosts]


def load_plan_file(path: Path, inventory: list[Host], get_bench: Callable[[str], Benchmark],
                   order: str = "given") -> list[HostPlan]:
    """Per-host plans from a plan file (format in the module docstring). Hosts with an empty
    list are left out; unknown hosts or benchmarks raise ValueError / KeyError."""
    data = yaml.safe_load(Path(path).read_text()) or {}
    return plans_from_dict(data.get("hosts") or {}, inventory, get_bench, order, source=str(path))


def plans_from_dict(entries: dict, inventory: list[Host], get_bench: Callable[[str], Benchmark],
                    order: str = "given", source: str = "plan") -> list[HostPlan]:
    """{hostname: [benchmark, ...]} -> per-host plans (a plan file's or session.yaml's)."""
    if not isinstance(entries, dict):
        raise ValueError(f"{source}: 'hosts' must map hostnames to benchmark lists")  # noqa: TRY004 - bad file content
    by_name = {h.hostname: h for h in inventory}
    if missing := [n for n in entries if n not in by_name]:
        raise ValueError(f"{source}: hosts not in the inventory: {', '.join(missing)}")
    for name, names in entries.items():
        if dupes := sorted({b for b in names or [] if names.count(b) > 1}):
            raise ValueError(f"{source}: {name} lists {', '.join(dupes)} more than once")
    return [(by_name[name], plan([get_bench(b) for b in names], order))
            for name, names in entries.items() if names]


def next_in_plan(plan_: list[Benchmark], position: int) -> Benchmark | None:
    return plan_[position + 1] if position + 1 < len(plan_) else None


def should_uninstall(current: Benchmark, next_bench: Benchmark | None) -> bool:
    """Keep the suite installed when the next benchmark on this host uses it too."""
    return next_bench is None or next_bench.suite != current.suite
