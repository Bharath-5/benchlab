"""Tiny network helpers shared by discovery and workers."""
from __future__ import annotations

import socket


def port_open(address: str, port: int, timeout: float = 2) -> bool:
    """True if a TCP connection to address:port succeeds within `timeout` seconds."""
    try:
        with socket.create_connection((address, port), timeout=timeout):
            return True
    except OSError:
        return False
