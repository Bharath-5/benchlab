"""Tiny network helpers shared by discovery and workers.

MAC addresses let benchlab find a worker again when DHCP hands it a new IP after a reboot:
the controller looks the MAC up in its own ARP (neighbour) table, sweeping the subnet first
if needed so the table is fresh. This only works when the worker is on the controller's
LAN segment (ARP doesn't cross routers).
"""
from __future__ import annotations

import ipaddress
import re
import socket
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

PROC_ARP = Path("/proc/net/arp")
_MAC_RE = re.compile(r"([0-9a-f]{1,2}[:-]){5}[0-9a-f]{1,2}", re.IGNORECASE)
_IP_RE = re.compile(r"\b(\d{1,3}(?:\.\d{1,3}){3})\b")


def port_open(address: str, port: int, timeout: float = 2) -> bool:
    """True if a TCP connection to address:port succeeds within `timeout` seconds."""
    try:
        with socket.create_connection((address, port), timeout=timeout):
            return True
    except OSError:
        return False


def normalize_mac(mac: str) -> str:
    """'AA-BB-C-...' / 'aa:bb:0c:...' -> 'aa:bb:0c:...'; '' for empty/all-zero/invalid."""
    parts = re.split(r"[:-]", mac.strip().lower())
    if len(parts) != 6 or not all(re.fullmatch(r"[0-9a-f]{1,2}", p) for p in parts):
        return ""
    mac = ":".join(p.zfill(2) for p in parts)
    return "" if mac == "00:00:00:00:00:00" else mac


def parse_proc_arp(text: str) -> dict[str, str]:
    """/proc/net/arp -> {ip: mac}, skipping incomplete entries (flags 0x0)."""
    table = {}
    for line in text.splitlines()[1:]:
        cols = line.split()
        if len(cols) >= 4 and cols[2] != "0x0" and (mac := normalize_mac(cols[3])):
            table[cols[0]] = mac
    return table


def parse_arp_a(text: str) -> dict[str, str]:
    """`arp -a` output (Windows, macOS, BSD, net-tools) -> {ip: mac}."""
    table = {}
    for line in text.splitlines():
        ip, mac = _IP_RE.search(line), _MAC_RE.search(line)
        if ip and mac and (m := normalize_mac(mac.group(0))):
            table[ip.group(1)] = m
    return table


def arp_table() -> dict[str, str]:
    """The controller's current IPv4 neighbour table as {ip: mac}."""
    if sys.platform.startswith("linux") and PROC_ARP.exists():
        return parse_proc_arp(PROC_ARP.read_text())
    try:
        out = subprocess.run(["arp", "-a"], check=False, capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return {}
    return parse_arp_a(out)


def mac_for_ip(ip: str) -> str:
    """MAC of a LAN host we have just talked to ('' if unknown, e.g. it's behind a router)."""
    return arp_table().get(ip, "")


def ips_for_mac(mac: str) -> list[str]:
    mac = normalize_mac(mac)
    return [ip for ip, m in arp_table().items() if m == mac] if mac else []


def sweep(subnet: str, port: int, timeout: float = 0.3, workers: int = 128) -> None:
    """Knock on every address once so the kernel refreshes its ARP entries.

    A TCP connect needs ARP resolution first, so even a refused or dropped connection
    leaves the host's MAC in the table."""
    hosts = list(ipaddress.ip_network(subnet, strict=False).hosts())
    with ThreadPoolExecutor(max_workers=workers) as pool:
        list(pool.map(lambda ip: port_open(str(ip), port, timeout), hosts))


def find_ip_by_mac(mac: str, subnet: str, port: int, *, previous: str = "") -> str:
    """Current IP of the machine with this MAC that answers on `port`, or ''.

    Checks the ARP table first and sweeps `subnet` only if that fails. Stale entries are
    common right after a DHCP change (the old IP may still map to this MAC), so every
    candidate must actually answer on `port`; a new address is preferred over `previous`.
    """
    for attempt in range(2):
        if attempt:
            sweep(subnet, port)
        candidates = sorted(ips_for_mac(mac), key=lambda ip: ip == previous)
        for ip in candidates:
            if port_open(ip, port, timeout=2):
                return ip
    return ""
