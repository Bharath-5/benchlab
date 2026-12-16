"""Worker.reboot_and_wait() polling logic, driven by scripted port/boot-id answers (no SSH)."""
import itertools

import pytest

from benchlab.inventory import Host
from benchlab.remote.base import RemoteError, Worker
from benchlab.remote.local import LocalWorker


class ScriptedWorker(LocalWorker):
    """LocalWorker, but with the real (base-class) reboot logic and scripted answers."""
    reboot_and_wait = Worker.reboot_and_wait

    def __init__(self, tmp_path, ports, boot_ids):
        super().__init__(Host("fake", "127.0.0.1", os="local", extra={"workdir": str(tmp_path)}))
        self.ports, self.boot_ids, self.launched = iter(ports), iter(boot_ids), False

    def _launch_sysprep(self):
        self.launched = True

    def boot_id(self):
        v = next(self.boot_ids)
        if isinstance(v, Exception):
            raise v
        return v

    def _port_open(self, timeout=2):
        return next(self.ports)


def test_reboot_detected(tmp_path):
    # port: up (before), down, down, up but sshd not ready, up with a new boot id
    w = ScriptedWorker(tmp_path, [True, False, False, True, True], ["A", OSError("refused"), "B"])
    assert w.reboot_and_wait(poll=0) == ("A", "B")
    assert w.launched


def test_same_boot_id_is_not_a_reboot(tmp_path):
    w = ScriptedWorker(tmp_path, itertools.repeat(True), itertools.repeat("A"))
    with pytest.raises(RemoteError, match="new boot id"):
        w.reboot_and_wait(poll=0, down_timeout=0.01, up_timeout=0.05)


def test_reboot_never_comes_back(tmp_path):
    w = ScriptedWorker(tmp_path, itertools.repeat(False), ["A"])
    with pytest.raises(RemoteError):
        w.reboot_and_wait(poll=0, up_timeout=0.01)
