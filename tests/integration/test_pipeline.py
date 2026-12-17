"""End-to-end: the real conftest + test_benchmarks.py against two `os: local` fake hosts.

Runs pytest in a subprocess (serial and with -n 2) and checks the results layout,
CSV maths, suite-sharing cleanup, artifact collection and failure handling.
"""
import csv
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
HOSTS = ["fake1", "fake2", "fake3"]


@pytest.fixture
def env(tmp_path):
    inv = tmp_path / "hosts.yaml"
    inv.write_text(yaml.safe_dump({"hosts": [
        {"hostname": h, "ip": "127.0.0.1", "os": "local", "extra": {"workdir": str(tmp_path / h)}}
        for h in HOSTS]}))
    return {**os.environ, "BENCHLAB_INVENTORY": str(inv), "BENCHLAB_RESULTS": str(tmp_path / "results"),
           "BENCHLAB_LOCAL_CATALOGUE": str(tmp_path / "benchmarks.yaml")}


def run(env, *args, hosts=("--hosts", "fake1,fake2")):
    p = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
                        str(ROOT / "tests" / "test_benchmarks.py"), *hosts,
                        "--runs", "3", "--cooldown", "0", *args],
                       cwd=ROOT, env=env, capture_output=True, text=True, timeout=300)
    sessions = list(Path(env["BENCHLAB_RESULTS"]).iterdir())
    assert len(sessions) == 1, f"expected one shared session dir, got {sessions}\n{p.stdout}"
    return p, sessions[0]


def read_csv(path):
    with path.open(newline="") as f:
        return {r["Metric"]: r for r in csv.DictReader(f)}


@pytest.mark.parametrize("parallel", [[], ["-n", "2"]], ids=["serial", "parallel"])
def test_two_hosts_two_benchmarks_same_suite(env, tmp_path, parallel):
    p, s = run(env, "--benchmarks", "selftest-a,selftest-b", "-vv", *parallel)  # -q -vv = verbose
    assert p.returncode == 0, p.stdout + p.stderr
    assert "16 passed" in p.stdout

    if parallel:
        # "[gw1] [ 12%] PASSED tests/test_benchmarks.py::TestBenchmark::test_init[fake1-selftest-a]"
        procs = {h: set(re.findall(rf"\[(gw\d+)\](?: \[ *\d+%\])? PASSED \S+\[{h}-", p.stdout)) for h in HOSTS[:2]}
        assert all(len(v) == 1 for v in procs.values()), f"a host was split across processes: {procs}"
        assert procs["fake1"] != procs["fake2"], f"hosts did not run in parallel: {procs}"

    for h in HOSTS[:2]:
        steps = re.findall(rf"\[{h}-(selftest-\w)\] (\w+):", (s / h / "controller.log").read_text())
        order = [k for i, k in enumerate(steps) if i == 0 or steps[i - 1] != k]
        assert order == [(b, st) for b in ("selftest-a", "selftest-b")
                         for st in ("init", "setup", "execute", "cleanup")], order

    for h in HOSTS[:2]:
        hd = s / h
        assert (hd / "sysinfo.txt").exists()
        rows = read_csv(hd / f"{h}_selftest-a.csv")
        assert rows["Score"]["Run1"] == "101.0" and rows["Score"]["Avg"] == "102.0"
        assert list(rows["Score"]) == ["Metric", "Run1", "Run2", "Run3", "Avg", "Min", "Max", "StdDev", "CV%"]
        assert rows["Score"]["StdDev"] == "1.0" and rows["Score"]["CV%"] == "0.98"
        assert (hd / "device.json").exists()
        assert read_csv(hd / f"{h}_selftest-b.csv")["Score"]["Avg"] == "202.0"
        for b in ("selftest-a", "selftest-b"):
            for i in (1, 2, 3):
                run_dir = hd / b / "run_logs" / f"run{i}"
                assert (run_dir / "stdout.log").read_text().startswith("Score: ")
                assert (run_dir / "details.txt").exists()          # extra files come back too
            assert (hd / b / "system" / "journal.log").exists()
        log = (hd / "controller.log").read_text()
        assert "cleanup: keeping suite selftest - next is selftest-b" in log
        assert "cleanup: uninstalled suite selftest" in log
        # worker side cleaned up
        wd = tmp_path / h / "benchlab"
        assert not (wd / "runs" / "selftest-a").exists()
        assert not (wd / "suites" / "selftest").exists()

    summary = (s / "summary.csv").read_text().splitlines()
    assert summary[0] == "Benchmark,Metric,fake1,fake2"
    assert "selftest-a,Score,102.0,102.0" in summary


def test_failed_run_still_collects_logs_and_cleans_up(env):
    p, s = run(env, "--hosts", "fake1", "--benchmarks", "selftest-fail")
    assert p.returncode == 1
    assert "1 failed, 3 passed" in p.stdout, p.stdout
    out = s / "fake1" / "selftest-fail" / "run_logs" / "run1" / "stdout.log"
    assert "simulated crash" in out.read_text()
    assert not (s / "fake1" / "fake1_selftest-fail.csv").exists()


def test_plan_file_runs_a_different_list_per_host_in_parallel(env, tmp_path):
    """What the GUI does: one benchmark list per host, every host at once, progress as events."""
    plan = tmp_path / "plan.yaml"
    plan.write_text(yaml.safe_dump({"hosts": {"fake1": ["selftest-a", "selftest-b"],
                                              "fake2": ["selftest-fail"],
                                              "fake3": ["selftest-b"]}}))
    ev = tmp_path / "events.jsonl"
    p, s = run({**env, "BENCHLAB_EVENTS": str(ev)}, "-n", "3", "-v", hosts=("--plan", str(plan)))
    assert p.returncode == 1, p.stdout + p.stderr            # fake2's benchmark crashes
    assert "1 failed, 15 passed" in p.stdout, p.stdout
    assert read_csv(s / "fake1" / "fake1_selftest-b.csv")["Score"]["Avg"] == "202.0"
    assert read_csv(s / "fake3" / "fake3_selftest-b.csv")["Score"]["Avg"] == "202.0"
    # fake1's cleanup looked ahead in fake1's own list, not someone else's
    assert "keeping suite selftest - next is selftest-b" in (s / "fake1" / "controller.log").read_text()

    from benchlab import events
    evs, _ = events.read(ev)
    assert evs[0]["kind"] == "session" and evs[0]["plan"]["fake2"] == ["selftest-fail"]
    assert evs[0]["runs"] == 3 and evs[0]["results"] == str(s)
    assert evs[-1]["kind"] == "done" and evs[-1]["exitstatus"] == 1
    assert evs[-1]["summary"] == str(s / "summary.csv")
    done = {(e["case"], e["step"]): e for e in evs if e["kind"] == "step" and e["status"] != "start"}
    assert len(done) == 16
    assert done[("fake2-selftest-fail", "test_execute")]["status"] == "failed"
    assert "exited 3" in done[("fake2-selftest-fail", "test_execute")]["message"]
    assert done[("fake2-selftest-fail", "test_cleanup")]["status"] == "passed"
    runs = [e["run"] for e in evs if e["kind"] == "log" and e["case"] == "fake3-selftest-b" and "run" in e]
    assert runs == [1, 2, 3]
    workers = {h: {e["pid"] for e in evs if e.get("host") == h} for h in ("fake1", "fake2", "fake3")}
    assert all(len(v) == 1 for v in workers.values()) and len(set.union(*workers.values())) == 3


def test_plan_file_and_hosts_are_exclusive(env, tmp_path):
    plan = tmp_path / "plan.yaml"
    plan.write_text("hosts: {fake1: [selftest-a]}\n")
    p = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
                        str(ROOT / "tests" / "test_benchmarks.py"), "--plan", str(plan),
                        "--hosts", "fake1"], cwd=ROOT, env=env, capture_output=True, text=True,
                       check=False)
    assert p.returncode != 0 and "--plan replaces" in p.stderr


def test_custom_benchmark_is_copied_installed_run_and_removed(env, tmp_path):
    """hello-bench (suite: custom): a folder on the controller, copied to each worker."""
    p, s = run(env, "--benchmarks", "hello-bench", "--runs", "2", "-n", "2")
    assert p.returncode == 0, p.stdout + p.stderr
    for h in ("fake1", "fake2"):
        rows = read_csv(s / h / f"{h}_hello-bench.csv")
        assert float(rows["Score"]["Avg"]) > 0 and "Avg" in rows["Score"]
        log = (s / h / "controller.log").read_text()
        assert "setup: installing suite hello-bench" in log
        assert "cleanup: uninstalled suite hello-bench" in log
        wd = tmp_path / h / "benchlab"
        assert not (wd / "src" / "hello-bench").exists() and not (wd / "suites" / "hello-bench").exists()


def test_resume_runs_only_what_has_no_result(env, tmp_path):
    """After an interruption (power cut): --resume finishes the session in the same folder."""
    plan = tmp_path / "plan.yaml"
    plan.write_text(yaml.safe_dump({"hosts": {"fake1": ["selftest-a", "selftest-b"],
                                              "fake2": ["selftest-fail"]}}))
    p, s = run(env, "--runs", "2", hosts=("--plan", str(plan)))
    assert p.returncode == 1, p.stdout + p.stderr                  # fake2 fails
    meta = yaml.safe_load((s / "session.yaml").read_text())
    assert meta["plan"] == {"fake1": ["selftest-a", "selftest-b"], "fake2": ["selftest-fail"]}
    assert meta["runs"] == 2 and meta["status"] == "incomplete" and meta["exitstatus"] == 1

    # Pretend the power went out: selftest-b never finished, selftest-a stopped before cleanup.
    (s / "fake1" / "fake1_selftest-b.csv").unlink()
    (s / "fake1" / "selftest-a" / ".complete").unlink()
    before_a = (s / "fake1" / "fake1_selftest-a.csv").read_text()

    ev = tmp_path / "resume.jsonl"
    p, s2 = run({**env, "BENCHLAB_EVENTS": str(ev)}, "-v", hosts=("--resume", str(s)))
    assert s2 == s                                                  # no new session folder
    assert "1 failed, 8 passed, 3 skipped" in p.stdout, p.stdout     # 3 = selftest-a's first steps
    assert (s / "fake1" / "fake1_selftest-a.csv").read_text() == before_a   # not measured again
    assert read_csv(s / "fake1" / "fake1_selftest-b.csv")["Score"]["Run2"] == "202.0"   # runs=2 kept
    assert (s / "fake1" / "selftest-a" / ".complete").exists()     # its cleanup ran this time
    meta = yaml.safe_load((s / "session.yaml").read_text())
    assert len(meta["resumed"]) == 1 and meta["status"] == "incomplete"   # fake2 still fails
    from benchlab import events
    evs, _ = events.read(ev)
    assert evs[0]["kind"] == "session" and evs[0]["resumed"] is True
    skipped = {(e["case"], e["step"]) for e in evs if e["kind"] == "step" and e["status"] == "skipped"}
    assert all(e["message"].startswith("resume: ") for e in evs
               if e["kind"] == "step" and e["status"] == "skipped")
    assert ("fake1-selftest-a", "test_execute") in skipped and ("fake1-selftest-a", "test_cleanup") not in skipped
    assert not any(c == "fake1-selftest-b" for c, _ in skipped)
    assert "selftest-a,Score" in (s / "summary.csv").read_text()


def test_resume_needs_a_session_record(env, tmp_path):
    p = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
                        str(ROOT / "tests" / "test_benchmarks.py"), "--resume", str(tmp_path)],
                       cwd=ROOT, env=env, capture_output=True, text=True, check=False)
    assert p.returncode != 0 and "no session.yaml" in p.stderr
