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
HOSTS = ["fake1", "fake2"]


@pytest.fixture
def env(tmp_path):
    inv = tmp_path / "hosts.yaml"
    inv.write_text(yaml.safe_dump({"hosts": [
        {"hostname": h, "ip": "127.0.0.1", "os": "local", "extra": {"workdir": str(tmp_path / h)}}
        for h in HOSTS]}))
    return {**os.environ, "BENCHLAB_INVENTORY": str(inv), "BENCHLAB_RESULTS": str(tmp_path / "results")}


def run(env, *args):
    p = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
                        str(ROOT / "tests" / "test_benchmarks.py"), "--hosts", "all",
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
        procs = {h: set(re.findall(rf"\[(gw\d+)\](?: \[ *\d+%\])? PASSED \S+\[{h}-", p.stdout)) for h in HOSTS}
        assert all(len(v) == 1 for v in procs.values()), f"a host was split across processes: {procs}"
        assert procs["fake1"] != procs["fake2"], f"hosts did not run in parallel: {procs}"

    for h in HOSTS:
        steps = re.findall(rf"\[{h}-(selftest-\w)\] (\w+):", (s / h / "controller.log").read_text())
        order = [k for i, k in enumerate(steps) if i == 0 or steps[i - 1] != k]
        assert order == [(b, st) for b in ("selftest-a", "selftest-b")
                         for st in ("init", "setup", "execute", "cleanup")], order

    for h in HOSTS:
        hd = s / h
        assert (hd / "sysinfo.txt").exists()
        rows = read_csv(hd / f"{h}_selftest-a.csv")
        assert rows["Score"]["Run1"] == "101.0" and rows["Score"]["Avg"] == "102.0"
        assert list(rows["Score"]) == ["Metric", "Run1", "Run2", "Run3", "Avg"]
        assert read_csv(hd / f"{h}_selftest-b.csv")["Score"]["Avg"] == "202.0"
        for b in ("selftest-a", "selftest-b"):
            for i in (1, 2, 3):
                run_dir = hd / b / "run_logs" / f"run{i}"
                assert (run_dir / "stdout.log").read_text().startswith(f"Score: ")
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
