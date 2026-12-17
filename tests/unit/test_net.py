"""MAC helpers and finding a host again by MAC (ARP table and sweeps are faked)."""
from benchlab import net
from benchlab.discover import Found, reconcile
from benchlab.inventory import Host

PROC_ARP = """\
IP address       HW type     Flags       HW address            Mask     Device
192.168.0.120    0x1         0x2         B8:27:EB:12:34:56     *        wlan0
192.168.0.99     0x1         0x0         00:00:00:00:00:00     *        wlan0
192.168.0.1      0x1         0x2         aa:bb:cc:dd:ee:ff     *        wlan0
"""

WINDOWS_ARP = """\
Interface: 192.168.0.10 --- 0x7
  Internet Address      Physical Address      Type
  192.168.0.1           aa-bb-cc-dd-ee-ff     dynamic
  192.168.0.120         b8-27-eb-12-34-56     dynamic
  224.0.0.22            01-00-5e-00-00-16     static
"""

MACOS_ARP = "? (192.168.0.120) at b8:27:eb:2:4:6 on en0 ifscope [ethernet]\n"


def test_normalize_mac():
    assert net.normalize_mac("B8-27-EB-12-34-56") == "b8:27:eb:12:34:56"
    assert net.normalize_mac("b8:27:eb:2:4:6") == "b8:27:eb:02:04:06"
    assert net.normalize_mac("00:00:00:00:00:00") == ""
    assert net.normalize_mac("(incomplete)") == ""


def test_parse_proc_arp_skips_incomplete():
    assert net.parse_proc_arp(PROC_ARP) == {"192.168.0.120": "b8:27:eb:12:34:56",
                                            "192.168.0.1": "aa:bb:cc:dd:ee:ff"}


def test_parse_arp_a_windows_and_macos():
    t = net.parse_arp_a(WINDOWS_ARP)
    assert t["192.168.0.120"] == "b8:27:eb:12:34:56" and "192.168.0.10" not in t
    assert net.parse_arp_a(MACOS_ARP) == {"192.168.0.120": "b8:27:eb:02:04:06"}


def fake_lan(monkeypatch, table, listening, after_sweep=None):
    """ARP table `table`; `listening` IPs answer on any port; a sweep swaps in after_sweep."""
    state = {"table": dict(table), "swept": False}

    def sweep(subnet, port, **_):
        state["swept"] = True
        if after_sweep is not None:
            state["table"] = dict(after_sweep)

    monkeypatch.setattr(net, "arp_table", lambda: state["table"])
    monkeypatch.setattr(net, "sweep", sweep)
    monkeypatch.setattr(net, "port_open", lambda ip, port, timeout=2: ip in listening)
    return state


MAC = "b8:27:eb:12:34:56"


def test_find_prefers_new_ip_over_stale_entry(monkeypatch):
    # Right after a DHCP change both the old and the new IP can map to the MAC.
    state = fake_lan(monkeypatch, {"10.0.0.5": MAC, "10.0.0.9": MAC}, listening={"10.0.0.5", "10.0.0.9"})
    assert net.find_ip_by_mac(MAC, "10.0.0.0/24", 22, previous="10.0.0.5") == "10.0.0.9"
    assert not state["swept"]


def test_find_ignores_stale_entry_that_does_not_answer(monkeypatch):
    fake_lan(monkeypatch, {"10.0.0.9": MAC}, listening={"10.0.0.5"},
             after_sweep={"10.0.0.9": MAC, "10.0.0.5": MAC})
    assert net.find_ip_by_mac(MAC, "10.0.0.0/24", 22, previous="10.0.0.9") == "10.0.0.5"


def test_find_sweeps_when_table_is_empty(monkeypatch):
    state = fake_lan(monkeypatch, {}, listening={"10.0.0.7"}, after_sweep={"10.0.0.7": MAC})
    assert net.find_ip_by_mac(MAC.upper(), "10.0.0.0/24", 22) == "10.0.0.7"
    assert state["swept"]


def test_find_gives_up(monkeypatch):
    fake_lan(monkeypatch, {}, listening=set())
    assert net.find_ip_by_mac(MAC, "10.0.0.0/24", 22) == ""


def test_reconcile_moves_host_and_backfills_mac():
    hosts = [Host("rpi", "10.0.0.5", mac=MAC), Host("win", "10.0.0.20")]
    found = [Found("10.0.0.9", "rpi", [22], mac=MAC),
             Found("10.0.0.20", "win", [22], mac="aa:bb:cc:dd:ee:01")]
    changes = reconcile(found, hosts)
    assert hosts[0].ip == "10.0.0.9" and hosts[1].mac == "aa:bb:cc:dd:ee:01"
    assert len(changes) == 2
    assert reconcile(found, hosts) == []        # idempotent
