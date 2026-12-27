"""The four steps every (host, benchmark) case goes through, in this order.

Skipped unless --hosts is given (see conftest.py). Results land in results/<session>/<host>/;
benchlab/collect.py documents the layout. Steps use only the Worker and Benchmark interfaces,
so they work unchanged for every OS.
"""
from __future__ import annotations

import time

import pytest

from benchlab import planning
from benchlab.collect import collect_execution
from benchlab.results import GPU_FILE, NOISY_CV, complete_marker, noisy_metrics, write_csv

pytestmark = pytest.mark.hardware


class TestBenchmark:
    def test_init(self, case, worker, say):
        """Fetch the benchmark onto the worker (git clone, or a network share)."""
        say("init: fetching sources")
        case.bench.init(worker)

    def test_setup(self, case, worker, opts, say):
        """Install the suite unless it's already there, register it, reboot via sysprep."""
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
            say(f"setup: rebooted, boot_id {old[:8]} -> {new[:8]}")

    def test_execute(self, case, worker, opts, host_dir, say):
        """N passes -> copy everything back -> parse -> <host>_<bench>.csv (RunN + Avg)."""
        bench, host = case.bench, case.host.hostname
        bench_dir = host_dir / bench.name                    # controller side
        remote_runs = bench.runs_dir(worker)                 # worker side
        worker.remove(remote_runs)
        worker.make_dir(remote_runs)

        since = worker.now()
        exit_codes: list[int] = []
        try:
            for i in range(1, opts["runs"] + 1):
                say(f"execute: run {i}/{opts['runs']}", run=i, runs=opts["runs"])
                rc = worker.run_pass(bench.run_command(worker),
                                     worker.join(remote_runs, f"run{i}"), timeout=bench.run_timeout)
                exit_codes.append(rc)
                if rc != 0:
                    break
                if i < opts["runs"]:
                    time.sleep(opts["cooldown"])
        finally:
            # Always bring the logs home: a failed run is exactly when they are needed.
            for problem in collect_execution(worker, bench, bench_dir, since):
                say(f"execute: collection problem: {problem}")
            say(f"execute: logs copied to {bench_dir}")

        run_dir = lambda i: bench_dir / "run_logs" / f"run{i}"   # noqa: E731
        for i, rc in enumerate(exit_codes, 1):
            assert rc == 0, f"run {i} exited {rc}; see {run_dir(i)}"

        parsed = []
        for i in range(1, opts["runs"] + 1):
            metrics = bench.parse_run(run_dir(i))
            assert metrics, f"run {i}: no metrics parsed from {run_dir(i) / bench.result_file}"
            parsed.append(metrics)
        if device := bench.measured_device(run_dir(1)):
            say(f"execute: measured on {device}")
            (bench_dir / GPU_FILE).write_text(device + "\n")

        csv_path = write_csv(host_dir / f"{host}_{bench.name}.csv", parsed)
        say(f"execute: wrote {csv_path}")
        for metric, cv in noisy_metrics(csv_path):
            say(f"execute: noisy: {metric} varies {cv:.1f}% between runs "
                f"(over {NOISY_CV:g}%; consider more runs or a longer cooldown)")

    def test_cleanup(self, case, worker, next_benchmark, say, session_dir):
        """Remove run logs on the worker; uninstall only if the next benchmark's suite differs."""
        bench = case.bench
        worker.remove(bench.runs_dir(worker))
        if planning.should_uninstall(bench, next_benchmark):
            was_installed = bench.is_installed(worker)
            bench.uninstall(worker)       # also removes partial installs and sources
            say(f"cleanup: uninstalled suite {bench.suite}" if was_installed
                else f"cleanup: suite {bench.suite} was not installed; removed leftovers")
        else:
            say(f"cleanup: keeping suite {bench.suite} - next is {next_benchmark.name}")
        if case.failed_step is None:        # measured and cleaned up: --resume skips it
            marker = complete_marker(session_dir, case.host.hostname, bench.name)
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.touch()
