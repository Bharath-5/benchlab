"""Discover hosts on the LAN and onboard the ones you choose.

    python -m benchlab.discover --subnet 192.168.1.0/24

For each responsive host you can [a]dd it (username + password once) or [s]kip it.
The password is only used to install the controller's SSH key (and optionally a
sudoers drop-in); it is never written to disk.

Each host's MAC address is recorded too, so benchlab can find it again if DHCP gives it a
new IP (e.g. across the sysprep reboot). Re-running discover also refreshes the IPs of
known hosts by MAC, and fills in the MAC of hosts added before MACs were recorded.
"""
from __future__ import annotations

import argparse
import ipaddress
import socket
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

from rich.console import Console
from rich.prompt import Confirm, Prompt
from rich.table import Table

from benchlab import inventory
from benchlab.inventory import NAME, Host, safe_name
from benchlab.net import mac_for_ip, port_open

console = Console()
PORTS = {22: "ssh", 5985: "winrm", 3389: "rdp", 445: "smb"}


@dataclass
class Found:
    ip: str
    hostname: str
    open_ports: list[int]
    ssh_banner: str = ""
    mac: str = ""

    @property
    def os_guess(self) -> str:
        b = self.ssh_banner.lower()
        if "windows" in b or (5985 in self.open_ports or 3389 in self.open_ports):
            return "windows"
        if self.ssh_banner:
            return "linux"
        return "unknown"


def _ssh_banner(ip: str, timeout: float) -> str:
    try:
        with socket.create_connection((ip, 22), timeout=timeout) as s:
            s.settimeout(timeout)
            return s.recv(256).decode(errors="replace").strip()
    except OSError:
        return ""


def probe(ip: str, timeout: float = 0.5) -> Found | None:
    open_ports = [p for p in PORTS if port_open(ip, p, timeout)]
    if not open_ports:
        return None
    try:
        hostname = socket.gethostbyaddr(ip)[0]
    except OSError:
        hostname = ip
    banner = _ssh_banner(ip, timeout * 2) if 22 in open_ports else ""
    return Found(ip, hostname, open_ports, banner)


def scan(subnet: str, workers: int = 128, timeout: float = 0.5) -> list[Found]:
    net = ipaddress.ip_network(subnet, strict=False)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = pool.map(lambda ip: probe(str(ip), timeout), net.hosts())
    found = sorted((r for r in results if r), key=lambda f: ipaddress.ip_address(f.ip))
    for f in found:            # we just connected to each one, so the ARP table knows them
        f.mac = mac_for_ip(f.ip)
    return found


def reconcile(found: list[Found], hosts: list[Host]) -> list[str]:
    """Bring known hosts up to date with a scan, in place. Returns what changed.

    - same MAC, different IP  -> the host moved (DHCP): take the new IP
    - same IP, no MAC on file -> record the MAC (hosts added before MACs were stored)
    """
    by_mac = {f.mac: f for f in found if f.mac}
    by_ip = {f.ip: f for f in found}
    changes = []
    for h in hosts:
        if h.mac and (f := by_mac.get(h.mac)) and f.ip != h.ip:
            changes.append(f"{h.hostname}: ip {h.ip} -> {f.ip} (matched by MAC {h.mac})")
            h.ip = f.ip
        elif not h.mac and (f := by_ip.get(h.ip)) and f.mac:
            changes.append(f"{h.hostname}: recorded MAC {f.mac}")
            h.mac = f.mac
    return changes


def default_subnet() -> str:
    """Best-effort /24 of the controller's primary interface."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.connect(("10.255.255.255", 1))  # no packet is sent for UDP connect
        ip = s.getsockname()[0]
    return str(ipaddress.ip_network(f"{ip}/24", strict=False))


def onboard(found: Found) -> Host | None:
    from benchlab.remote.onboarding import (
        onboard_with_password,  # lazy: fabric is slow to import
    )

    os_ = Prompt.ask("  OS", choices=["linux", "windows"],
                     default=found.os_guess if found.os_guess != "unknown" else "linux")
    user = Prompt.ask("  Username")
    password = Prompt.ask("  Password (used once, not stored)", password=True)
    if os_ == "linux":
        display = Prompt.ask("  Display mode (x11 = desktop, drm = headless)",
                             choices=["x11", "drm"], default="x11")
    else:
        display = Prompt.ask("  Run benchmarks in (desktop = logged-in session, needs autologon; "
                             "console = SSH session, no GUI)", choices=["desktop", "console"],
                             default="desktop")
    host = Host(hostname=safe_name(short_name(found.hostname)), ip=found.ip, os=os_, user=user,
                display=display, mac=found.mac)
    sudoers = os_ == "linux" and Confirm.ask(
        "  Install passwordless-sudo drop-in for this user (needed for reboot/package install)?",
        default=True)
    try:
        onboard_with_password(host, password, install_sudoers=sudoers)
    except Exception as e:  # noqa: BLE001 - report and let user continue
        console.print(f"  [red]Onboarding failed:[/] {e}")
        return None
    default = safe_name(remote_hostname(host) or found.ip)
    while not NAME.match(name := Prompt.ask("  Name for this worker", default=default)):
        console.print("  [red]Use letters, digits, . _ - only (it becomes a folder name).[/]")
    host.hostname = name
    if not host.mac:
        console.print("  [yellow]MAC unknown (host behind a router?): if its IP changes, "
                      "update hosts.yaml by hand.[/]")
    console.print(f"  [green]Key installed; {host.hostname} added.[/]")
    return host


def short_name(name: str) -> str:
    """'rpi.local' -> 'rpi', but leave IP addresses alone."""
    try:
        ipaddress.ip_address(name)
        return name
    except ValueError:
        return name.split(".")[0]


def remote_hostname(host: Host) -> str:
    """Ask the machine itself (works even when reverse DNS doesn't)."""
    from benchlab.remote import get_worker
    try:
        with get_worker(host) as w:
            return short_name(w.run("hostname").stdout.strip())
    except Exception:  # noqa: BLE001
        return ""


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--subnet", help="CIDR to scan (default: your /24)")
    ap.add_argument("--timeout", type=float, default=0.5)
    ap.add_argument("--scan-only", action="store_true", help="list hosts, don't onboard")
    args = ap.parse_args(argv)

    subnet = args.subnet or default_subnet()
    console.print(f"Scanning [bold]{subnet}[/] ...")
    found = scan(subnet, timeout=args.timeout)

    table = Table("#", "IP", "MAC", "Hostname", "Open ports", "OS guess")
    for i, f in enumerate(found, 1):
        table.add_row(str(i), f.ip, f.mac or "?", f.hostname,
                      ", ".join(f"{p}/{PORTS[p]}" for p in f.open_ports), f.os_guess)
    console.print(table)
    if args.scan_only or not found:
        return

    hosts = inventory.load()
    if changes := reconcile(found, hosts):
        inventory.save(hosts)
        for c in changes:
            console.print(f"[cyan]Inventory updated:[/] {c}")

    known_ips = {h.ip for h in hosts}
    known_macs = {h.mac for h in hosts if h.mac}
    known_names = {h.hostname for h in hosts}
    for f in found:
        known = f.ip in known_ips or f.mac in known_macs or short_name(f.hostname) in known_names
        tag = " [dim](already in inventory)[/]" if known else ""
        choice = Prompt.ask(f"[bold]{f.hostname}[/] ({f.ip}){tag}  \\[a]dd / \\[s]kip / \\[q]uit",
                            choices=["a", "s", "q"], default="s")
        if choice == "q":
            break
        if choice == "a" and (host := onboard(f)):
            inventory.upsert(host)
    console.print(f"Inventory: {inventory.INVENTORY_FILE}")


if __name__ == "__main__":
    main()
