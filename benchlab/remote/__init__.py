"""Worker factory and one-time password onboarding."""
from __future__ import annotations

import re
import tempfile
from pathlib import Path

from benchlab.inventory import Host, ensure_controller_key
from benchlab.remote.base import CmdResult, RemoteError, Worker

__all__ = ["CmdResult", "RemoteError", "Worker", "get_worker", "connect_with_password"]

_SAFE_USER = re.compile(r"^[a-z_][a-z0-9_.-]{0,31}$", re.I)


def get_worker(host: Host) -> Worker:
    if host.os == "linux":
        from benchlab.remote.linux import LinuxWorker
        return LinuxWorker(host)
    if host.os == "local":
        from benchlab.remote.local import LocalWorker  # dry runs / framework self-tests
        return LocalWorker(host)
    if host.os == "windows":
        from benchlab.remote.windows import WindowsWorker  # phase 2
        return WindowsWorker(host)
    raise ValueError(f"unknown os {host.os!r} for {host.hostname}")


def connect_with_password(host: Host, password: str, *, install_sudoers: bool = True) -> None:
    """Use the password once to install the controller key (and a sudoers drop-in)."""
    from fabric import Config, Connection

    if not _SAFE_USER.match(host.user):
        raise ValueError(f"refusing unusual username {host.user!r}")
    pub = Path(str(ensure_controller_key()) + ".pub").read_text().strip()

    if host.os != "linux":
        raise NotImplementedError("Windows onboarding arrives in phase 2 (M5)")

    cfg = Config(overrides={"sudo": {"password": password}})
    with Connection(host.address, user=host.user, port=host.port, config=cfg,
                    connect_timeout=10,
                    connect_kwargs={"password": password, "look_for_keys": False,
                                    "allow_agent": False}) as c:
        c.run("umask 077; mkdir -p ~/.ssh; touch ~/.ssh/authorized_keys", hide=True)
        c.run(f"grep -qxF '{pub}' ~/.ssh/authorized_keys || echo '{pub}' >> ~/.ssh/authorized_keys",
              hide=True)
        if install_sudoers:
            with tempfile.NamedTemporaryFile("w", suffix=".sudoers", delete=False) as f:
                f.write(f"# installed by benchlab controller\n{host.user} ALL=(ALL) NOPASSWD: ALL\n")
            tmp = "/tmp/benchlab.sudoers"
            c.put(f.name, tmp)
            Path(f.name).unlink()
            c.sudo(f"visudo -cf {tmp}", hide=True)
            c.sudo(f"install -m 0440 -o root -g root {tmp} /etc/sudoers.d/benchlab", hide=True)
            c.run(f"rm -f {tmp}", hide=True)

    # Prove key auth works before we call it done.
    w = get_worker(host)
    try:
        w.run("true")
        if install_sudoers:
            w.sudo("true")
    finally:
        w.close()
