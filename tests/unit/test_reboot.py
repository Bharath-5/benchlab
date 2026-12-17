"""Worker.reboot_and_wait() polling logic, driven by scripted port/boot-id answers (no SSH)."""
import itertools

import pytest

from benchlab import inventory
from benchlab.inventory import Host
from benchlab.remote import base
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


MAC = "b8:27:eb:12:34:56"


def test_reboot_follows_dhcp_change_by_mac(tmp_path, monkeypatch):
    """After the reboot the old IP stays dark; relocate() finds the new one by MAC,
    and the new IP is saved to the inventory."""
    inv = tmp_path / "hosts.yaml"
    inventory.save([Host("fake", "10.0.0.5", mac=MAC)], inv)
    real_update = inventory.update
    monkeypatch.setattr(inventory, "update", lambda name, **kw: real_update(name, inv, **kw))
    monkeypatch.setattr(base, "find_ip_by_mac", lambda mac, subnet, port, previous: "10.0.0.9")
    monkeypatch.setattr(base, "mac_for_ip", lambda ip: MAC)

    w = ScriptedWorker(tmp_path, [], ["A", "B"])
    w.host.ip, w.host.mac = "10.0.0.5", MAC
    w._port_open = lambda timeout=2: w.host.ip == "10.0.0.9"
    assert w.reboot_and_wait(poll=0, relocate_after=0) == ("A", "B")
    assert w.host.ip == "10.0.0.9"
    assert inventory.load(inv)[0].ip == "10.0.0.9"


def test_someone_else_on_our_old_ip_is_not_accepted(tmp_path, monkeypatch):
    monkeypatch.setattr(base, "mac_for_ip", lambda ip: "aa:aa:aa:aa:aa:aa")
    monkeypatch.setattr(base, "find_ip_by_mac", lambda *a, **k: "")
    w = ScriptedWorker(tmp_path, itertools.repeat(True), itertools.chain(["A"], itertools.repeat("Z")))
    w.host.mac = MAC
    with pytest.raises(RemoteError):
        w.reboot_and_wait(poll=0, down_timeout=0.01, up_timeout=0.05)


def test_no_mac_means_no_relocation(tmp_path):
    w = ScriptedWorker(tmp_path, [], [])
    assert w.relocate() is False
