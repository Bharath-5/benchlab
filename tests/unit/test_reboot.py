"""reboot_and_wait() logic with a fake worker (no SSH)."""
import itertools

import pytest

from benchlab.inventory import Host
from benchlab.remote.base import RemoteError, Worker


class FakeWorker(Worker):
    workdir = "/tmp/x"

    def __init__(self, ports, boot_ids):
        super().__init__(Host("fake", "127.0.0.1"))
        self.ports, self.boot_ids, self.launched = iter(ports), iter(boot_ids), False

    def run(self, *a, **k): ...
    def sudo(self, *a, **k): ...
    def put(self, *a): ...
    def get(self, *a): ...
    def join(self, *p): return "/".join(p)
    def close(self): ...
    def _launch_sysprep(self): self.launched = True
    def boot_id(self):
        v = next(self.boot_ids)
        if isinstance(v, Exception):
            raise v
        return v
    def _port_open(self, timeout=2): return next(self.ports)
    # unused by these tests
    def _archive_dir(self, d): ...
    def _remove(self, p): ...
    def is_dir(self, p): ...
    def run_pass(self, *a, **k): ...
    def now(self): ...
    def system_logs(self, since): ...
    def sysinfo(self): ...


def test_reboot_detected():
    # up, down, down, up(ssh not ready), up(new id)
    w = FakeWorker([True, False, False, True, True], ["A", OSError("refused"), "B"])
    assert w.reboot_and_wait(poll=0) == ("A", "B")
    assert w.launched


def test_reboot_never_comes_back():
    w = FakeWorker(itertools.repeat(False), ["A"])
    with pytest.raises(RemoteError):
        w.reboot_and_wait(poll=0, up_timeout=0.01)
