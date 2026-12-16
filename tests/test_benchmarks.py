"""Hardware tests: one case per (host, benchmark), four ordered steps.

Skipped unless --hosts is given. See conftest.py for the options.
Results land in results/<session>/<host>/ (see benchlab/collect.py for the layout).
"""
from __future__ import annotations

import shlex
import time

import pytest

from benchlab import benchmarks
from benchlab.collect import collect_execution
from benchlab.results import write_csv

pytestmark = pytest.mark.hardware


class TestBenchmark:
    def test_init(self, case, worker, say):
        """Fetch the benchmark (git clone, or network share - see the suite's init())."""
        say("init: fetching sources")
        case.bench.init(worker)

    def test_setup(self, case, worker, opts, say):
        """Install (unless the suite is already there), register, reboot via sysprep."""
        bench = case.bench
        if bench.is_installed(worker):
            say(f"setup: suite {bench.suite} already installed - reusing")
        else:
            say(f"setup: installing suite {bench.suite} (can take a while)")
            bench.install(worker)
        assert bench.is_installed(worker), "install finished but suite not found"
        bench.register(worker)

        if not opts["skip_reboot"]:
            say("setup: sysprep reboot")
            old, new = worker.reboot_and_wait()
            assert old != new
            say(f"setup: rebooted, boot_id {old[:8]} -> {new[:8]}")

    def test_execute(self, case, worker, opts, host_dir, say):
        """N passes -> everything copied back -> <host>_<bench>.csv with RunN + Avg columns."""
        bench, host = case.bench, case.host.hostname
        bench_dir = host_dir / bench.name
        remote_root = bench.runs_dir(worker)
        worker.run(f"rm -rf {shlex.quote(remote_root)} && mkdir -p {shlex.quote(remote_root)}")

        since = worker.now()
        exit_codes: list[int] = []
        try:
            for i in range(1, opts["runs"] + 1):
                say(f"execute: run {i}/{opts['runs']}")
                rc = worker.run_pass(bench.run_command(worker), worker.join(remote_root, f"run{i}"),
                                     timeout=bench.run_timeout)
                exit_codes.append(rc)
                if rc != 0:
                    break
                if i < opts["runs"]:
                    time.sleep(opts["cooldown"])
        finally:
            # Always bring logs home - a failed run is exactly when you need them.
            for problem in collect_execution(worker, bench, bench_dir, since):
                say(f"execute: collection problem: {problem}")
            say(f"execute: logs copied to {bench_dir}")

        for i, rc in enumerate(exit_codes, 1):
            assert rc == 0, f"run {i} exited {rc}; see {bench_dir / 'run_logs' / f'run{i}'}"

        parsed = []
        for i in range(1, opts["runs"] + 1):
            metrics = bench.parse_run(bench_dir / "run_logs" / f"run{i}")
            assert metrics, f"run {i}: no metrics parsed from {bench_dir / 'run_logs' / f'run{i}'}"
            parsed.append(metrics)

        csv_path = write_csv(host_dir / f"{host}_{bench.name}.csv", parsed)
        case.data["csv"] = csv_path
        say(f"execute: wrote {csv_path}")

    def test_cleanup(self, case, worker, next_benchmark, say):
        """Remove run logs on the worker; uninstall only if the next benchmark's suite differs."""
        bench = case.bench
        worker.run(f"rm -rf {shlex.quote(bench.runs_dir(worker))}")
        if benchmarks.should_uninstall(bench, next_benchmark):
            was_installed = bench.is_installed(worker)
            bench.uninstall(worker)       # also removes partial installs/sources
            say(f"cleanup: uninstalled suite {bench.suite}" if was_installed
                else f"cleanup: suite {bench.suite} was not installed; removed leftovers")
        else:
            say(f"cleanup: keeping suite {bench.suite} - next is {next_benchmark.name}")
