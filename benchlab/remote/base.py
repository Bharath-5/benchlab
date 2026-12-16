"""OS-agnostic worker interface. Tests and benchmarks only talk to this."""
from __future__ import annotations

import socket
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
