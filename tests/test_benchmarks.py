"""Hardware tests: one case per (host, benchmark), four ordered steps.

Skipped unless --hosts is given. See conftest.py for the options.
"""
from __future__ import annotations

import shlex
import time

import pytest

from benchlab import benchmarks
from benchlab.results import write_csv

pytestmark = pytest.mark.hardware


class TestBenchmark:
    def test_init(self, case, worker):
        """Fetch the benchmark (git clone, or network share - see the benchmark's init())."""
        case.bench.init(worker)

    def test_setup(self, case, worker, opts):
        """Install (unless the suite is already there), register, reboot via sysprep."""
        if case.bench.is_installed(worker):
            print(f"{case.bench.suite} already installed - reusing")
        else:
            case.bench.install(worker)
        assert case.bench.is_installed(worker), "install finished but suite not found"
        case.bench.register(worker)

        if not opts["skip_reboot"]:
            old, new = worker.reboot_and_wait()
            assert old != new
            print(f"rebooted: boot_id {old[:8]} -> {new[:8]}")

    def test_execute(self, case, worker, opts, session_dir):
        """N runs -> logs copied back -> <hostname>_<benchmark>.csv with RunN + Avg columns."""
        bench, host = case.bench, case.host.hostname
        remote_dir = bench.runs_dir(worker)
        worker.run(f"rm -rf {shlex.quote(remote_dir)} && mkdir -p {shlex.quote(remote_dir)}")
        local_logs = session_dir / host / "run_logs" / bench.name

        parsed = []
        for i in range(1, opts["runs"] + 1):
            log = worker.join(remote_dir, f"run{i}.log")
            r = worker.run(
                f"cd {shlex.quote(remote_dir)} && timeout {int(bench.run_timeout)} "
                f"bash -c {shlex.quote(bench.run_command(worker))} > {shlex.quote(log)} 2>&1",
                check=False)
            local = local_logs / f"run{i}.log"
            worker.get(log, local)
            assert r.ok, f"run {i} exited {r.exit_code}; see {local}"
            metrics = bench.parse(local.read_text(errors="replace"))
            assert metrics, f"run {i}: no metrics parsed from {local}"
            parsed.append(metrics)
            if i < opts["runs"]:
                time.sleep(opts["cooldown"])

        csv_path = write_csv(session_dir / host / f"{host}_{bench.name}.csv", parsed)
        case.data["csv"] = csv_path
        print(f"wrote {csv_path}")

    def test_cleanup(self, case, worker, next_benchmark):
        """Remove run logs; uninstall only if the next benchmark uses a different suite."""
        bench = case.bench
        worker.run(f"rm -rf {shlex.quote(bench.runs_dir(worker))}")
        if benchmarks.should_uninstall(bench, next_benchmark):
            was_installed = bench.is_installed(worker)
            bench.uninstall(worker)       # also removes partial installs/sources
            print(f"uninstalled suite {bench.suite}" if was_installed
                  else f"suite {bench.suite} was not installed; removed leftovers")
        else:
            print(f"keeping suite {bench.suite}: next is {next_benchmark.name}")
