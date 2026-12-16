"""Workers: how benchlab talks to machines. `get_worker(host)` picks the class by `host.os`."""
from __future__ import annotations

from benchlab.inventory import Host
from benchlab.remote.base import CmdResult, RemoteError, Worker

__all__ = ["CmdResult", "RemoteError", "Worker", "get_worker"]


def get_worker(host: Host) -> Worker:
    if host.os == "linux":
        from benchlab.remote.linux import LinuxWorker
        return LinuxWorker(host)
    if host.os == "local":
        from benchlab.remote.local import LocalWorker  # dry runs / framework self-tests
        return LocalWorker(host)
    if host.os == "windows":
        raise NotImplementedError(f"{host.hostname}: Windows workers arrive in phase 2 "
                                  f"(see README 'Windows plan')")
    raise ValueError(f"{host.hostname}: unknown os {host.os!r} (expected linux, windows or local)")
