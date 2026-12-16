"""pytest wiring for benchlab.

    pytest --hosts all --benchmarks glmark2,glmark2-shading --runs 3 --cooldown 60

Each (host, benchmark) pair becomes one *case*, and every case runs the steps
init -> setup -> execute -> cleanup in that order. Cases run host by host, benchmarks
in the order given. If a step fails, the remaining steps of that case are skipped,
except cleanup, which always runs.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import pytest

from benchlab import benchmarks, inventory, results
from benchlab.benchmarks.base import Benchmark
from benchlab.inventory import Host
from benchlab.remote import Worker, get_worker

STEPS = ["test_init", "test_setup", "test_execute", "test_cleanup"]
ALWAYS_RUN = {"test_cleanup"}


@dataclass
class Case:
    host: Host
    bench: Benchmark
    order: tuple[int, int]
    data: dict = field(default_factory=dict)   # shared between steps of this case
    failed_step: str | None = None

    @property
    def id(self) -> str:
        return f"{self.host.hostname}-{self.bench.name}"


# --- options ----------------------------------------------------------------
def pytest_addoption(parser):
    g = parser.getgroup("benchlab")
    g.addoption("--hosts", default="", help="comma list of inventory hostnames, or 'all'")
    g.addoption("--benchmarks", default=None,
                help=f"comma list, run in this order (default glmark2; "
                     f"known: {', '.join(benchmarks.CATALOGUE)})")
    g.addoption("--runs", type=int, default=3)
    g.addoption("--cooldown", type=float, default=60, help="seconds to wait between runs")
    g.addoption("--skip-reboot", action="store_true", help="debug: don't run sysprep")


def pytest_configure(config):
    if config.getoption("--benchmarks") and not config.getoption("--hosts"):
        # Asked for benchmarks but no machines: fail loudly instead of skipping quietly.
        names = ", ".join(h.hostname for h in inventory.load()) or "(none - run python -m benchlab.discover)"
        raise pytest.UsageError(
            f"--benchmarks given without --hosts. Add --hosts all or --hosts <name>.\n"
            f"Inventory hosts: {names}")


def _selected_hosts(config) -> list[Host]:
    want = config.getoption("--hosts")
    if not want:
        return []
    hosts = inventory.load()
    if want == "all":
        return hosts
    names = [n.strip() for n in want.split(",") if n.strip()]
    by_name = {h.hostname: h for h in hosts}
    missing = [n for n in names if n not in by_name]
    if missing:
        raise pytest.UsageError(f"hosts not in {inventory.INVENTORY_FILE}: {missing}")
    return [by_name[n] for n in names]


def _selected_benchmarks(config) -> list[Benchmark]:
    try:
        return [benchmarks.get(n.strip()) for n in (config.getoption("--benchmarks") or "glmark2").split(",")
                if n.strip()]
    except KeyError as e:
        raise pytest.UsageError(str(e)) from None


# --- parametrization & ordering ---------------------------------------------
def pytest_generate_tests(metafunc):
    if "case" not in metafunc.fixturenames:
        return
    config = metafunc.config
    if not hasattr(config, "_benchlab_cases"):
        hosts, benches = _selected_hosts(config), _selected_benchmarks(config)
        config._benchlab_cases = [Case(h, b, (hi, bi))
                                  for hi, h in enumerate(hosts) for bi, b in enumerate(benches)]
        # plan[hostname] = ordered benchmark list -> used by cleanup to look ahead
        config._benchlab_plan = {h.hostname: benches for h in hosts}
    cases = config._benchlab_cases
    if not cases:
        metafunc.parametrize("case", [pytest.param(None, marks=pytest.mark.skip(
            reason="hardware tests need --hosts all or --hosts <name>[,<name>] (see inventory/hosts.yaml)"))], ids=["no-hosts"])
        return
    metafunc.parametrize("case", cases, ids=[c.id for c in cases])


def pytest_collection_modifyitems(config, items):
    """Order: host, then benchmark, then step - so each case runs start to finish."""
    def key(item):
        cs = getattr(item, "callspec", None)
        case = cs.params.get("case") if cs else None
        if case is None or item.originalname not in STEPS:
            return (-1, -1, -1)
        return (*case.order, STEPS.index(item.originalname))
    items.sort(key=key)


# --- incremental steps ------------------------------------------------------
def _case_of(item) -> Case | None:
    cs = getattr(item, "callspec", None)
    return cs.params.get("case") if cs else None


def pytest_runtest_setup(item):
    case = _case_of(item)
    if case and case.failed_step and item.originalname not in ALWAYS_RUN:
        pytest.skip(f"previous step {case.failed_step} failed")


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(item, call):
    report = yield
    case = _case_of(item)
    if case and report.failed and case.failed_step is None:
        case.failed_step = item.originalname
    return report


# --- fixtures ---------------------------------------------------------------
@pytest.fixture(scope="session")
def _workers():
    pool: dict[str, Worker] = {}
    yield pool
    for w in pool.values():
        w.close()


@pytest.fixture
def worker(case: Case, _workers) -> Worker:
    if case.host.hostname not in _workers:
        _workers[case.host.hostname] = get_worker(case.host)
    return _workers[case.host.hostname]


@pytest.fixture(scope="session")
def session_dir(request) -> Path:
    d = results.new_session_dir()
    request.config._benchlab_session_dir = d
    return d


@pytest.fixture
def opts(request):
    o = request.config.getoption
    return {"runs": o("--runs"), "cooldown": o("--cooldown"), "skip_reboot": o("--skip-reboot")}


@pytest.fixture
def next_benchmark(case: Case, request) -> Benchmark | None:
    plan = request.config._benchlab_plan[case.host.hostname]
    idx = case.order[1] + 1
    return plan[idx] if idx < len(plan) else None


def pytest_terminal_summary(terminalreporter, config):
    d = getattr(config, "_benchlab_session_dir", None)
    if d:
        terminalreporter.write_sep("=", f"benchlab results: {d}")
