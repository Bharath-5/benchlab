"""Inventory of worker hosts, stored in inventory/hosts.yaml (no passwords, ever)."""
from __future__ import annotations

import os
import re
import subprocess
from dataclasses import asdict, dataclass, field
from pathlib import Path

import yaml

PROJECT_ROOT = Path(__file__).resolve().parent.parent
INVENTORY_FILE = Path(os.environ.get("BENCHLAB_INVENTORY", PROJECT_ROOT / "inventory" / "hosts.yaml"))
CONTROLLER_KEY = PROJECT_ROOT / "inventory" / "controller_key"
# Host names become folder names (results/<session>/<host>/) and can come from reverse DNS
# or the worker itself, so only these characters: no "/", "\\", ".." or spaces.
NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


def safe_name(name: str, fallback: str = "host") -> str:
    """`name` made usable as a host name: other characters become "-"."""
    s = re.sub(r"[^A-Za-z0-9._-]+", "-", str(name)).strip("-._")[:64].replace("..", "-")
    return s if NAME.match(s) else fallback


@dataclass
class Host:
    hostname: str
    ip: str
    os: str = "linux"          # linux | windows | local (fake worker for tests)
    user: str = ""
    display: str = "x11"       # linux: x11 | drm;  windows: desktop | console
    port: int = 22
    mac: str = ""              # lets benchlab find the host again if DHCP changes its IP
    extra: dict = field(default_factory=dict)

    def __post_init__(self):
        if not NAME.match(str(self.hostname)):
            raise ValueError(f"host name {self.hostname!r} may only use letters, digits, . _ - "
                             f"(and must start with a letter or digit)")

    @property
    def address(self) -> str:
        return self.ip or self.hostname


def load(path: Path = INVENTORY_FILE) -> list[Host]:
    if not path.exists():
        return []
    data = yaml.safe_load(path.read_text()) or {}
    try:
        return [Host(**h) for h in data.get("hosts", [])]
    except ValueError as e:
        raise ValueError(f"{path}: {e}") from None


def save(hosts: list[Host], path: Path = INVENTORY_FILE) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")             # write + rename: readers never see half a file
    tmp.write_text(yaml.safe_dump({"hosts": [asdict(h) for h in hosts]}, sort_keys=False))
    os.replace(tmp, path)


def upsert(host: Host, path: Path = INVENTORY_FILE) -> None:
    hosts = [h for h in load(path) if h.hostname != host.hostname]
    hosts.append(host)
    save(hosts, path)


def remove(hostname: str, path: Path = INVENTORY_FILE) -> bool:
    """Drop a host from the inventory. True if it was there."""
    hosts = load(path)
    keep = [h for h in hosts if h.hostname != hostname]
    if len(keep) != len(hosts):
        save(keep, path)
    return len(keep) != len(hosts)


def update(hostname: str, path: Path = INVENTORY_FILE, **fields) -> None:
    """Change some fields of one host in place (e.g. its new ip after a DHCP change).

    Holds an exclusive lock for the read-modify-write, because pytest-xdist workers for
    different hosts may update the same file at the same time."""
    if not path.exists():
        return
    with open(path.with_suffix(".lock"), "w") as lock:
        _lock(lock)
        hosts = load(path)
        for h in hosts:
            if h.hostname == hostname:
                for k, v in fields.items():
                    setattr(h, k, v)
        save(hosts, path)


def _lock(f) -> None:
    try:
        import fcntl
        fcntl.flock(f, fcntl.LOCK_EX)          # released when the file is closed
    except ImportError:                        # Windows controller
        import msvcrt
        msvcrt.locking(f.fileno(), msvcrt.LK_LOCK, 1)


def ensure_controller_key(key: Path = CONTROLLER_KEY) -> Path:
    """Create the controller's ed25519 key pair on first use; return the private key path."""
    if not key.exists():
        key.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            ["ssh-keygen", "-t", "ed25519", "-N", "", "-C", "benchlab-controller", "-f", str(key)],
            check=True, capture_output=True,
        )
    return key
