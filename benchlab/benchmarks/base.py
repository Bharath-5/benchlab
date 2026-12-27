"""Benchmark plugin interface.

Two concepts:
  * suite     - the thing that gets installed (a Python class, registered with @register_suite)
  * benchmark - one named workload of a suite, defined as data in catalogue.yaml
                (e.g. 3DMark Fire Strike and Night Raid are two benchmarks of suite "3dmark")

Cleanup only uninstalls a suite when the next benchmark on that host uses another suite.
"""
from __future__ import annotations

import json
import tempfile
from abc import ABC, abstractmethod
from pathlib import Path
from typing import ClassVar

from benchlab.parsers import Metrics, Parser
from benchlab.remote import Worker


class Benchmark(ABC):
    suite: ClassVar[str]                     # set by @register_suite
    parser: ClassVar[Parser]                 # declarative parser (see benchlab/parsers.py)
    result_file: ClassVar[str] = "stdout.log"  # file in each run dir that `parser` reads
    os_support: ClassVar[tuple[str, ...]] = ("linux",)
    run_timeout: float = 1800
    local: bool = False                      # defined in inventory/benchmarks.yaml

    def __init__(self, name: str, **options):
        self.name = name
        self.options = options

    def __repr__(self) -> str:
        return f"<{type(self).__name__} {self.name} suite={self.suite}>"

    # --- lifecycle ---------------------------------------------------------
    @abstractmethod
    def init(self, w: Worker) -> None:
        """Fetch sources/installers onto the worker (git clone or network share)."""

    @abstractmethod
    def install(self, w: Worker) -> None:
        """Install the suite. Should be idempotent."""

    @abstractmethod
    def is_installed(self, w: Worker) -> bool: ...

    @abstractmethod
    def run_command(self, w: Worker) -> str:
        """Command for one pass. It runs with cwd = that run's dir; stdout/stderr go to
        stdout.log there. Anything else it writes into cwd is collected too."""

    @abstractmethod
    def uninstall(self, w: Worker) -> None: ...

    def version(self, w: Worker) -> str:
        return "unknown"

    def artifact_paths(self, w: Worker) -> list[str]:
        """Extra remote files/dirs the suite writes *outside* the run dir (e.g. 3DMark's
        Documents folder). Copied back after execution into <bench>/artifacts/."""
        return []

    def measured_device(self, run_dir: Path) -> str:
        """The GPU that a pass used, if the benchmark says so ('' if not). Logged, because on a
        machine with two GPUs it can be another one than the summary's device rows name."""
        return ""

    # --- parsing -----------------------------------------------------------
    def parse(self, text: str) -> Metrics:
        return self.parser.parse(text)

    def parse_run(self, run_dir: Path) -> Metrics:
        f = run_dir / self.result_file
        return self.parse(f.read_text(errors="replace")) if f.exists() else {}

    # --- paths -------------------------------------------------------------
    def suite_dir(self, w: Worker) -> str:
        return w.join(w.workdir, "suites", self.suite)

    def runs_dir(self, w: Worker) -> str:
        return w.join(w.workdir, "runs", self.name)

    # --- registry (on the worker: <workdir>/registry.json) -----------------
    def register(self, w: Worker) -> None:
        reg = read_registry(w)
        reg[self.suite] = {"path": self.suite_dir(w), "version": self.version(w)}
        write_registry(w, reg)

    def unregister(self, w: Worker) -> None:
        reg = read_registry(w)
        reg.pop(self.suite, None)
        write_registry(w, reg)


def _registry_path(w: Worker) -> str:
    return w.join(w.workdir, "registry.json")


def read_registry(w: Worker) -> dict:
    with tempfile.TemporaryDirectory() as d:
        local = Path(d) / "registry.json"
        try:
            w.get(_registry_path(w), local)
        except (FileNotFoundError, OSError):
            return {}
        return json.loads(local.read_text() or "{}")


def write_registry(w: Worker, reg: dict) -> None:
    with tempfile.TemporaryDirectory() as d:
        local = Path(d) / "registry.json"
        local.write_text(json.dumps(reg, indent=2))
        w.put(local, _registry_path(w))
