"""pytest wiring for benchlab.

    pytest --hosts all --benchmarks glmark2,glmark2-shading --runs 3 --cooldown 60 [-n 4]

Each (host, benchmark) pair is one *case*; a case runs init -> setup -> execute -> cleanup.
Within a host, cases run in plan order (see --order). With -n N (pytest-xdist), hosts run in
parallel: every case of a host is put in one xdist group, so one process owns that host and
runs its steps in order, while other processes drive other hosts at the same time.

If a step fails, the remaining steps of that case are skipped, except cleanup, which always runs.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from benchlab import benchmarks, inventory, results
from benchlab.benchmarks.base import Benchmark
from benchlab.inventory import Host
from benchlab.remote import Worker, get_worker

STEPS = ["test_init", "test_setup", "test_execute", "test_cleanup"]
ALWAYS_RUN = {"test_cleanup"}
SESSION_KEY = "benchlab_session_dir"


@dataclass
class Case:
    host: Host
    bench: Benchmark
    order: tuple[int, int]                      # (host index, position in host's plan)
    data: dict = field(default_factory=dict)    # shared between steps of this case
    failed_step: str | None = None

    @property
    def id(self) -> str:
        return f"{self.host.hostname}-{self.bench.name}"


# --- options ----------------------------------------------------------------
def pytest_addoption(parser):
    g = parser.getgroup("benchlab")
    g.addoption("--hosts", default="", help="comma list of inventory hostnames, or 'all'")
    g.addoption("--benchmarks", default=None,
                help="comma list (default glmark2); see benchlab/benchmarks/catalogue.yaml")
    g.addoption("--order", choices=["given", "suite"], default="given",
                help="'suite' groups benchmarks of one suite together so it's installed once")
    g.addoption("--runs", type=int, default=3)
    g.addoption("--cooldown", type=float, default=60, help="seconds to wait between runs")
    g.addoption("--skip-reboot", action="store_true", help="debug: don't run sysprep")


def _is_xdist_worker(config) -> bool:
    return hasattr(config, "workerinput")


class _XdistController:
    """Registered only on the xdist controller: hands the shared results dir to workers."""

    def __init__(self, session_dir: Path):
        self.session_dir = session_dir

    def pytest_configure_node(self, node):
        node.workerinput[SESSION_KEY] = str(self.session_dir)


def pytest_configure(config):
    if config.getoption("--benchmarks") and not config.getoption("--hosts"):
        # Asked for benchmarks but no machines: fail loudly instead of skipping quietly.
        names = ", ".join(h.hostname for h in inventory.load()) or "(none - run python -m benchlab.discover)"
        raise pytest.UsageError(
            f"--benchmarks given without --hosts. Add --hosts all or --hosts <name>.\n"
            f"Inventory hosts: {names}")

    # Parallel runs need one process per host, so force xdist's 'loadgroup' distribution.
    dist = getattr(config.option, "dist", "no")
    if dist == "load":                  # what xdist picks by default for -n N
        config.option.dist = "loadgroup"
    elif dist not in ("no", "loadgroup"):
        raise pytest.UsageError(f"--dist {dist} would split a host's steps across processes; "
                                f"use --dist loadgroup (the default with -n)")

    config._benchlab_session_dir = None
    if _is_xdist_worker(config):
        # Workers re-parse the original command line (plain `-n N`), so they don't see the
        # switch above. Without this they never tag items with their host group and the
        # controller's loadgroup scheduler silently degrades to 'load' - steps of one host
        # would then run in different processes at the same time.
        config.option.loadgroup = True
        if SESSION_KEY in config.workerinput:
            config._benchlab_session_dir = Path(config.workerinput[SESSION_KEY])
    elif config.getoption("--hosts") and not config.option.collectonly:
        config._benchlab_session_dir = results.new_session_dir()
        if config.pluginmanager.hasplugin("xdist"):
            config.pluginmanager.register(_XdistController(config._benchlab_session_dir))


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
    names = (config.getoption("--benchmarks") or "glmark2").split(",")
    try:
        benches = [benchmarks.get(n.strip()) for n in names if n.strip()]
        return benchmarks.plan(benches, config.getoption("--order"))
    except (KeyError, ValueError) as e:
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
            reason="hardware tests need --hosts all or --hosts <name>[,<name>] "
                   "(see inventory/hosts.yaml)"))], ids=["no-hosts"])
        return
    metafunc.parametrize("case", [
        pytest.param(c, id=c.id, marks=pytest.mark.xdist_group(c.host.hostname)) for c in cases
    ])


def pytest_collection_modifyitems(config, items):
    """Order: host, then plan position, then step - so each case runs start to finish."""
    def key(item):
        case = _case_of(item)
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
    if case is None:
        return
    if case.host.os not in case.bench.os_support:
        pytest.skip(f"{case.bench.name} does not support {case.host.os}")
    if case.failed_step and item.originalname not in ALWAYS_RUN:
        pytest.skip(f"previous step {case.failed_step} failed")


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(item, call):
    report = yield
    case = _case_of(item)
    if case and report.failed and case.failed_step is None:
        case.failed_step = item.originalname
    return report


# --- logging: results/<session>/<host>/controller.log -----------------------
_host_handlers: dict[str, logging.Handler] = {}


def host_logger(hostname: str, host_dir: Path) -> logging.Logger:
    log = logging.getLogger(f"benchlab.host.{hostname}")
    log.setLevel(logging.DEBUG)
    if hostname not in _host_handlers:
        h = logging.FileHandler(host_dir / "controller.log")
        h.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(message)s"))
        log.addHandler(h)
        _host_handlers[hostname] = h
    return log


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
    w = _workers[case.host.hostname]
    if not w.reachable():
        # One short line instead of a paramiko traceback per step.
        pytest.fail(f"{case.host.hostname} unreachable at {case.host.address}:{case.host.port} "
                    f"(powered off / off network / sshd down?)", pytrace=False)
    return w


@pytest.fixture(scope="session")
def session_dir(request) -> Path:
    d = request.config._benchlab_session_dir
    assert d is not None, "session dir not initialised (no --hosts?)"
    return d


@pytest.fixture
def host_dir(case: Case, session_dir: Path, worker: Worker) -> Path:
    """results/<session>/<host>/ - this host's folder; first use writes sysinfo.txt."""
    d = session_dir / case.host.hostname
    first = not d.exists()
    d.mkdir(parents=True, exist_ok=True)
    host_logger(case.host.hostname, d)
    if first:
        try:
            (d / "sysinfo.txt").write_text(worker.sysinfo())
        except Exception as e:  # noqa: BLE001 - informational only
            worker.log.warning("sysinfo failed: %s", e)
    return d


@pytest.fixture
def say(case: Case, host_dir: Path):
    """Progress message -> controller.log and (with -s) the console."""
    log = host_logger(case.host.hostname, host_dir)

    def _say(msg: str) -> None:
        line = f"[{case.id}] {msg}"
        log.info(line)
        print(f"{time.strftime('%H:%M:%S')} {line}", flush=True)
    return _say


@pytest.fixture
def opts(request):
    o = request.config.getoption
    return {"runs": o("--runs"), "cooldown": o("--cooldown"), "skip_reboot": o("--skip-reboot")}


@pytest.fixture
def next_benchmark(case: Case, request) -> Benchmark | None:
    plan = request.config._benchlab_plan[case.host.hostname]
    idx = case.order[1] + 1
    return plan[idx] if idx < len(plan) else None


# --- end of session (controller only) ---------------------------------------
def pytest_sessionfinish(session):
    config = session.config
    d = config._benchlab_session_dir
    if _is_xdist_worker(config) or d is None or not d.exists():
        return
    config._benchlab_summary = results.write_summary(d)


def pytest_terminal_summary(terminalreporter, config):
    d = getattr(config, "_benchlab_session_dir", None)
    if d and not _is_xdist_worker(config):
        terminalreporter.write_sep("=", f"benchlab results: {d}")
        if s := getattr(config, "_benchlab_summary", None):
            terminalreporter.write_line(f"cross-device summary: {s}")
