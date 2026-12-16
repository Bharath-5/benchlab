"""OS-agnostic worker interface. Tests and benchmarks only talk to this."""
from __future__ import annotations

import logging
import socket
import tarfile
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path

from benchlab.inventory import Host


@dataclass
class CmdResult:
    stdout: str
    stderr: str
    exit_code: int

    @property
    def ok(self) -> bool:
        return self.exit_code == 0


class RemoteError(RuntimeError):
    pass


class Worker(ABC):
    """One remote machine. Concrete classes: LinuxWorker, WindowsWorker."""

    #: remote working directory (relative paths in run/put/get are not resolved against it)
    workdir: str

    def __init__(self, host: Host):
        self.host = host
        # Every command + its output goes here; conftest attaches <host>/controller.log.
        self.log = logging.getLogger(f"benchlab.host.{host.hostname}")

    # --- primitives -------------------------------------------------------
    @abstractmethod
    def run(self, cmd: str, *, timeout: float | None = None, check: bool = True) -> CmdResult: ...

    @abstractmethod
    def sudo(self, cmd: str, *, timeout: float | None = None, check: bool = True) -> CmdResult: ...

    @abstractmethod
    def put(self, local: Path | str, remote: str) -> None: ...

    @abstractmethod
    def get(self, remote: str, local: Path | str) -> None: ...

    @abstractmethod
    def boot_id(self) -> str:
        """A value that changes on every boot."""

    @abstractmethod
    def _launch_sysprep(self) -> None:
        """Copy the sysprep script over and start it detached (it reboots the box)."""

    @abstractmethod
    def close(self) -> None: ...

    @abstractmethod
    def _archive_dir(self, remote_dir: str) -> str:
        """Pack remote_dir into a .tar.gz on the worker; return its remote path."""

    @abstractmethod
    def _remove(self, remote_path: str) -> None: ...

    @abstractmethod
    def is_dir(self, remote_path: str) -> bool: ...

    @abstractmethod
    def run_pass(self, cmd: str, cwd: str, *, timeout: float) -> int:
        """Run one benchmark pass with cwd=`cwd`, stdout+stderr -> cwd/stdout.log, killed after
        `timeout` seconds. Returns the exit code (never raises on a non-zero exit)."""

    @abstractmethod
    def now(self) -> float:
        """Worker's clock, epoch seconds (used to slice system logs)."""

    @abstractmethod
    def system_logs(self, since: float) -> dict[str, str]:
        """{filename: text} of OS logs since `since` (kernel log, journal, event log...)."""

    @abstractmethod
    def sysinfo(self) -> str:
        """Human-readable hardware/OS/driver snapshot."""

    # --- shared helpers ---------------------------------------------------
    def fetch_dir(self, remote_dir: str, local_dir: Path | str) -> Path:
        """Copy a whole remote directory tree back (one tar, one transfer)."""
        local_dir = Path(local_dir)
        local_dir.mkdir(parents=True, exist_ok=True)
        archive = self._archive_dir(remote_dir)
        tmp = local_dir.with_name(local_dir.name + ".tar.gz")
        try:
            self.get(archive, tmp)
            with tarfile.open(tmp) as tf:
                tf.extractall(local_dir, filter="data")   # refuses ../ and absolute paths
        finally:
            tmp.unlink(missing_ok=True)
            self._remove(archive)
        return local_dir

    def _log_result(self, cmd: str, res: CmdResult) -> None:
        self.log.debug("$ %s\n[exit %s]\n%s%s", cmd, res.exit_code, res.stdout,
                       f"[stderr]\n{res.stderr}" if res.stderr else "")

    @abstractmethod
    def join(self, *parts: str) -> str:
        """Join remote path parts with the worker's separator."""

    # --- reboot handling (shared) ----------------------------------------
    def reboot_and_wait(self, *, down_timeout: float = 180, up_timeout: float = 900,
                        poll: float = 5) -> tuple[str, str]:
        """Run sysprep (reboots once), wait until it's back with a new boot id.

        Returns (old_boot_id, new_boot_id).
        """
        old = self.boot_id()
        self._launch_sysprep()
        self.close()

        deadline = time.monotonic() + down_timeout
        while time.monotonic() < deadline and self._port_open():
            time.sleep(poll)
        # If we never saw it go down (very fast reboot), the boot id check below still catches it.

        deadline = time.monotonic() + up_timeout
        last_err: Exception | None = None
        while time.monotonic() < deadline:
            time.sleep(poll)
            if not self._port_open():
                continue
            try:
                new = self.boot_id()
            except Exception as e:  # noqa: BLE001 - sshd may be up but not accepting yet
                last_err = e
                self.close()
                continue
            if new != old:
                return old, new
        raise RemoteError(f"{self.host.hostname} did not come back with a new boot id "
                          f"within {up_timeout}s (last error: {last_err})")

    def reachable(self) -> bool:
        return self._port_open(timeout=5)

    def _port_open(self, timeout: float = 2) -> bool:
        try:
            with socket.create_connection((self.host.address, self.host.port), timeout=timeout):
                return True
        except OSError:
            return False

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
