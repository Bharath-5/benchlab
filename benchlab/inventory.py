"""Inventory of worker hosts, stored in inventory/hosts.yaml (no passwords, ever)."""
from __future__ import annotations

import os
import subprocess
from dataclasses import asdict, dataclass, field
from pathlib import Path

import yaml

PROJECT_ROOT = Path(__file__).resolve().parent.parent
INVENTORY_FILE = Path(os.environ.get("BENCHLAB_INVENTORY", PROJECT_ROOT / "inventory" / "hosts.yaml"))
CONTROLLER_KEY = PROJECT_ROOT / "inventory" / "controller_key"


@dataclass
class Host:
    hostname: str
    ip: str
    os: str = "linux"          # linux | windows | local (fake worker for tests)
    user: str = ""
    display: str = "x11"       # linux: x11 | drm;  windows: desktop | console
    port: int = 22
    extra: dict = field(default_factory=dict)

    @property
    def address(self) -> str:
        return self.ip or self.hostname


def load(path: Path = INVENTORY_FILE) -> list[Host]:
    if not path.exists():
        return []
    data = yaml.safe_load(path.read_text()) or {}
    return [Host(**h) for h in data.get("hosts", [])]


def save(hosts: list[Host], path: Path = INVENTORY_FILE) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump({"hosts": [asdict(h) for h in hosts]}, sort_keys=False))


def upsert(host: Host, path: Path = INVENTORY_FILE) -> None:
    hosts = [h for h in load(path) if h.hostname != host.hostname]
    hosts.append(host)
    save(hosts, path)


def ensure_controller_key(key: Path = CONTROLLER_KEY) -> Path:
    """Create the controller's ed25519 key pair on first use; return the private key path."""
    if not key.exists():
        key.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            ["ssh-keygen", "-t", "ed25519", "-N", "", "-C", "benchlab-controller", "-f", str(key)],
            check=True, capture_output=True,
        )
    return key
