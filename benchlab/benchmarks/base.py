"""Benchmark plugin interface.

A benchmark belongs to a *suite* (the thing that gets installed). Several benchmarks
can share a suite, e.g. 3DMark Fire Strike and Night Raid both live in suite "3dmark".
Cleanup only uninstalls a suite when the next benchmark on that host uses another suite.
"""
from __future__ import annotations

import json
import tempfile
from abc import ABC, abstractmethod
from pathlib import Path

from benchlab.remote import Worker


class Benchmark(ABC):
    name: str            # unique id used on the command line, e.g. "glmark2"
    suite: str           # install unit shared between benchmarks
    run_timeout: float = 1800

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
        """Shell command that runs one pass and prints results to stdout."""

    @abstractmethod
    def parse(self, log_text: str) -> dict[str, float]:
        """Turn one run log into {metric: value}. Pure function: unit-testable."""

    @abstractmethod
    def uninstall(self, w: Worker) -> None: ...

    def version(self, w: Worker) -> str:
        return "unknown"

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
