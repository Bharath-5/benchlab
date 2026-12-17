"""pytest glue for benchlab. The *what* lives in benchlab/planning.py; this file only maps it
onto pytest.

    pytest --hosts all --benchmarks glmark2,glmark2-shading --runs 3 --cooldown 60 [-n 4]
    pytest --plan plan.yaml -n 10          # a different benchmark list per host
    pytest --resume results/<session> -n 10   # finish a session that was interrupted

How it fits together
  1. Options      --hosts/--benchmarks or --plan, --order/--runs/--cooldown/--skip-reboot
  2. Parametrize  every (host, benchmark) pair becomes a `case` for the 4 steps in
                  test_benchmarks.py; items are sorted host -> plan position -> step.
  3. Incremental  the first failed step of a case is remembered; its later steps are skipped,
                  except cleanup, which always runs.
  4. Parallel     with -n N (pytest-xdist) each case carries xdist_group(<hostname>) and the
                  'loadgroup' scheduler is forced: one process owns a host and runs its steps
                  in order; different hosts run in different processes at the same time.
  5. Results      the controller process creates results/<session>/ (records the plan in
                  session.yaml) and passes it to the xdist workers; each host gets
                  <session>/<host>/ with controller.log, sysinfo.txt and device.json.
                  summary.csv is written once everything has finished.
  7. Resume       --resume <session> re-runs that session's plan into the same folder:
                  cases with a result and a finished cleanup are skipped, cases with a result
                  but no cleanup only clean up, everything else runs again.
  6. Events       with BENCHLAB_EVENTS=<file>, progress is also written as JSON lines for
                  front-ends (benchlab/events.py; the GUI reads it).
"""
from __future__ import annotations

import json
import logging
import time
from pathlib import Path

import pytest

from benchlab import benchmarks, events, inventory, planning, results
from benchlab.results import case_csv, complete_marker
from benchlab.benchmarks.base import Benchmark
from benchlab.planning import Case
from benchlab.remote import Worker, get_worker

STEPS = ["test_init", "test_setup", "test_execute", "test_cleanup"]
ALWAYS_RUN = {"test_cleanup"}
SESSION_KEY = "benchlab_session_dir"   # key in xdist's workerinput


# ============================================================ 1. options
def pytest_addoption(parser):
    g = parser.getgroup("benchlab")
    g.addoption("--hosts", default="", help="'all' or a comma list of inventory hostnames")
    g.addoption("--benchmarks", default=None,
                help="comma list (default glmark2); see benchlab/benchmarks/catalogue.yaml")
    g.addoption("--plan", default=None,
                help="YAML file with one benchmark list per host (see benchlab/planning.py); "
                     "replaces --hosts/--benchmarks")
    g.addoption("--order", choices=planning.ORDERS, default="given",
                help="'suite' groups benchmarks of one suite so it is installed once per host")
    g.addoption("--runs", type=int, default=3, help="passes per benchmark")
    g.addoption("--cooldown", type=float, default=60, help="seconds to wait between passes")
    g.addoption("--skip-reboot", action="store_true", help="debug: don't run sysprep")
    g.addoption("--resume", default=None, metavar="SESSION",
                help="results/<session> folder of an interrupted run: run what has no result "
                     "yet, with that session's plan and settings")


def _has_plan(config) -> bool:
    return bool(config.getoption("--hosts") or config.getoption("--plan")
                or config.getoption("--resume"))


def _resume_meta(config) -> dict:
    """session.yaml of the --resume folder; its settings replace the command line's."""
    d = Path(config.getoption("--resume"))
    meta = results.read_session(d)
    if not meta or not meta.get("plan"):
        raise pytest.UsageError(f"--resume {d}: no session.yaml with a plan there (only "
                                f"sessions started by this version of benchlab can be resumed)")
    return meta


def pytest_configure(config):
    if config.getoption("--plan") and (config.getoption("--hosts") or config.getoption("--benchmarks")):
        raise pytest.UsageError("--plan replaces --hosts/--benchmarks; give one or the other")
    if config.getoption("--resume"):
        if config.getoption("--plan") or config.getoption("--hosts") or config.getoption("--benchmarks"):
            raise pytest.UsageError("--resume uses the session's own plan; drop --plan/--hosts/--benchmarks")
        meta = _resume_meta(config)
        o = config.option
        o.runs, o.cooldown = int(meta.get("runs", o.runs)), float(meta.get("cooldown", o.cooldown))
        o.order, o.skip_reboot = meta.get("order", o.order), bool(meta.get("skip_reboot", o.skip_reboot))
    if config.getoption("--benchmarks") and not config.getoption("--hosts"):
        # Asked for benchmarks but no machines: fail loudly instead of quietly skipping.
        names = ", ".join(h.hostname for h in inventory.load()) or "(none - run python -m benchlab.discover)"
        raise pytest.UsageError(f"--benchmarks given without --hosts. Add --hosts all or "
                                f"--hosts <name>.\nInventory hosts: {names}")
    _configure_xdist(config)
    _configure_session_dir(config)


# ============================================================ 2. parametrize + order
def pytest_generate_tests(metafunc):
    if "case" not in metafunc.fixturenames:
        return
    config = metafunc.config
    if not hasattr(config, "_benchlab_cases"):
        _build_plan(config)
    cases = config._benchlab_cases
    if not cases:
        metafunc.parametrize("case", [pytest.param(None, id="no-hosts", marks=pytest.mark.skip(
            reason="hardware tests need --hosts all or --hosts <name>[,<name>]"))])
        return
    metafunc.parametrize("case", [
        pytest.param(c, id=c.id, marks=pytest.mark.xdist_group(c.host.hostname)) for c in cases])


def _build_plan(config) -> None:
    spec, plan_file = config.getoption("--hosts"), config.getoption("--plan")
    order = config.getoption("--order")
    names = (config.getoption("--benchmarks") or "glmark2").split(",")
    try:
        if resume := config.getoption("--resume"):
            host_plans = planning.plans_from_dict(_resume_meta(config)["plan"], inventory.load(),
                                                  benchmarks.get, order, source=resume)
        elif plan_file:
            host_plans = planning.load_plan_file(plan_file, inventory.load(), benchmarks.get, order)
        else:
            hosts = planning.select_hosts(spec, inventory.load()) if spec else []
            benches = planning.plan([benchmarks.get(n.strip()) for n in names if n.strip()], order)
            host_plans = planning.same_plan(hosts, benches)
    except (KeyError, ValueError, OSError) as e:
        raise pytest.UsageError(str(e)) from None
    config._benchlab_host_plans = host_plans
    config._benchlab_cases = planning.build_cases(host_plans)
    if config.getoption("--resume"):
        d = Path(config.getoption("--resume"))
        for c in config._benchlab_cases:
            if case_csv(d, c.host.hostname, c.bench.name).exists():
                done = complete_marker(d, c.host.hostname, c.bench.name).exists()
                c.resume = "done" if done else "cleanup"


def pytest_collection_modifyitems(config, items):
    """Sort host -> plan position -> step, so each case runs start to finish. Other tests
    (unit/integration) keep their order and run first."""
    def key(item):
        case = _case_of(item)
        if case is None or item.originalname not in STEPS:
            return (-1, -1, -1)
        return (case.host_index, case.position, STEPS.index(item.originalname))
    items.sort(key=key)


# ============================================================ 3. incremental steps
def _case_of(item) -> Case | None:
    callspec = getattr(item, "callspec", None)
    return callspec.params.get("case") if callspec else None


def pytest_runtest_setup(item):
    case = _case_of(item)
    if case is None:
        return
    events.emit("step", case=case.id, host=case.host.hostname, bench=case.bench.name,
                step=item.originalname, status="start")
    if case.host.os not in case.bench.os_support:
        pytest.skip(f"{case.bench.name} does not support {case.host.os}")
    if case.resume == "done":
        pytest.skip("resume: already done in the interrupted session")
    if case.resume == "cleanup" and item.originalname != "test_cleanup":
        pytest.skip("resume: already measured in the interrupted session")
    if case.failed_step and item.originalname not in ALWAYS_RUN:
        pytest.skip(f"previous step {case.failed_step} failed")


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(item, call):
    report = yield
    case = _case_of(item)
    if case and report.failed and case.failed_step is None:   # includes fixture errors
        case.failed_step = item.originalname
    if case and item.originalname in STEPS and _step_finished(report):
        events.emit("step", case=case.id, host=case.host.hostname, bench=case.bench.name,
                    step=item.originalname, status=report.outcome, message=_reason(call, report))
    return report


def _step_finished(report) -> bool:
    """One event per step: its call phase, or the setup phase when that failed or skipped."""
    return report.when == "call" or (report.when == "setup" and not report.passed)


def _reason(call, report) -> str:
    if report.skipped and isinstance(report.longrepr, tuple):
        return str(report.longrepr[2]).removeprefix("Skipped: ")
    if report.failed and call.excinfo is not None:
        return call.excinfo.exconly()[:500]
    return ""


# ============================================================ 4. parallel (xdist)
def _is_xdist_worker(config) -> bool:
    return hasattr(config, "workerinput")


def _configure_xdist(config) -> None:
    dist = getattr(config.option, "dist", "no")
    if dist == "load":                       # what xdist picks by default for plain -n N
        config.option.dist = "loadgroup"
    elif dist not in ("no", "loadgroup"):
        raise pytest.UsageError(f"--dist {dist} would split a host's steps across processes; "
                                f"use --dist loadgroup (the default with -n)")
    if _is_xdist_worker(config):
        # Workers re-parse the original command line (plain -n N) and never see the switch
        # above. Without this they don't tag items with their group, the controller's
        # scheduler silently degrades to 'load', and one host's steps run in several processes
        # at once. Covered by tests/integration/test_pipeline.py[parallel].
        config.option.loadgroup = True


class _XdistController:
    """Registered on the controller only: hands the shared session dir to every worker."""

    def __init__(self, session_dir: Path):
        self.session_dir = session_dir

    def pytest_configure_node(self, node):
        node.workerinput[SESSION_KEY] = str(self.session_dir)


# ============================================================ 5. results + logging
def _configure_session_dir(config) -> None:
    config._benchlab_session_dir = None
    if _is_xdist_worker(config):
        if SESSION_KEY in config.workerinput:
            config._benchlab_session_dir = Path(config.workerinput[SESSION_KEY])
    elif _has_plan(config) and not config.option.collectonly:
        resume = config.getoption("--resume")
        config._benchlab_session_dir = Path(resume).resolve() if resume else results.new_session_dir()
        if config.pluginmanager.hasplugin("xdist"):
            config.pluginmanager.register(_XdistController(config._benchlab_session_dir))


_host_log_files: set[str] = set()


def host_logger(hostname: str, host_dir: Path) -> logging.Logger:
    """The per-host logger (also used by Worker); writes <host_dir>/controller.log."""
    log = logging.getLogger(f"benchlab.host.{hostname}")
    log.setLevel(logging.DEBUG)
    if hostname not in _host_log_files:
        handler = logging.FileHandler(host_dir / "controller.log")
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(message)s"))
        log.addHandler(handler)
        _host_log_files.add(hostname)
    return log


def pytest_sessionstart(session):
    config = session.config
    d = config._benchlab_session_dir
    if not _has_plan(config) or _is_xdist_worker(config) or d is None:
        return
    if not hasattr(config, "_benchlab_cases"):
        _build_plan(config)                  # with -n, collection only happens in the workers
    plan = {h.hostname: [b.name for b in p] for h, p in config._benchlab_host_plans}
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    if config.getoption("--resume"):
        resumed = (results.read_session(d) or {}).get("resumed") or []
        results.write_session(d, status="running", resumed=[*resumed, now])
    else:
        results.write_session(d, started=now, status="running", plan=plan,
                              runs=config.getoption("--runs"), cooldown=config.getoption("--cooldown"),
                              order=config.getoption("--order"),
                              skip_reboot=config.getoption("--skip-reboot"))
    events.emit("session", results=d, runs=config.getoption("--runs"), plan=plan,
                resumed=bool(config.getoption("--resume")))


def pytest_sessionfinish(session, exitstatus):
    config = session.config
    d = config._benchlab_session_dir
    if _is_xdist_worker(config):
        return
    summary = None
    if d is not None and d.exists():
        summary = config._benchlab_summary = results.write_summary(d)
        if _has_plan(config) and results.read_session(d) is not None:
            interrupted = exitstatus == pytest.ExitCode.INTERRUPTED
            results.write_session(d, finished=time.strftime("%Y-%m-%d %H:%M:%S"),
                                  exitstatus=int(exitstatus),
                                  status="stopped" if interrupted else
                                  "incomplete" if results.pending_cases(d) else "complete")
    if _has_plan(config):
        events.emit("done", exitstatus=int(exitstatus), results=d, summary=summary)


def pytest_terminal_summary(terminalreporter, config):
    d = getattr(config, "_benchlab_session_dir", None)
    if d and not _is_xdist_worker(config):
        terminalreporter.write_sep("=", f"benchlab results: {d}")
        if summary := getattr(config, "_benchlab_summary", None):
            terminalreporter.write_line(f"cross-device summary: {summary}")


# ============================================================ fixtures used by the steps
@pytest.fixture(scope="session")
def _workers():
    pool: dict[str, Worker] = {}      # one connection per host, per process
    yield pool
    for w in pool.values():
        w.close()


@pytest.fixture
def worker(case: Case, _workers) -> Worker:
    if case.host.hostname not in _workers:
        _workers[case.host.hostname] = get_worker(case.host)
    w = _workers[case.host.hostname]
    if not w.reachable():
        # One clear line instead of a paramiko traceback for every step.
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
    """results/<session>/<host>/. The first use per host also writes sysinfo.txt."""
    d = session_dir / case.host.hostname
    first = not d.exists()
    d.mkdir(parents=True, exist_ok=True)
    host_logger(case.host.hostname, d)
    if first:
        try:
            (d / "sysinfo.txt").write_text(worker.sysinfo())
        except Exception as e:  # noqa: BLE001 - informational only
            worker.log.warning("sysinfo failed: %s", e)
        try:
            (d / results.DEVICE_FILE).write_text(json.dumps(worker.facts(), indent=2))
        except Exception as e:  # noqa: BLE001 - informational only
            worker.log.warning("device facts failed: %s", e)
    return d


@pytest.fixture
def say(case: Case, host_dir: Path):
    """Progress message -> controller.log, and the console when run with -s."""
    log = host_logger(case.host.hostname, host_dir)

    def _say(msg: str, **fields) -> None:
        line = f"[{case.id}] {msg}"
        log.info(line)
        events.emit("log", case=case.id, host=case.host.hostname, message=msg, **fields)
        print(f"{time.strftime('%H:%M:%S')} {line}", flush=True)
    return _say


@pytest.fixture
def opts(request) -> dict:
    o = request.config.getoption
    return {"runs": o("--runs"), "cooldown": o("--cooldown"), "skip_reboot": o("--skip-reboot")}


@pytest.fixture
def next_benchmark(case: Case) -> Benchmark | None:
    return case.next_bench
