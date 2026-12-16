"""One-time onboarding of a worker using its password.

The password is used for this one session only and is never stored. It:
  1. installs the controller's public key (inventory/controller_key.pub) in ~/.ssh/authorized_keys
  2. optionally installs /etc/sudoers.d/benchlab (NOPASSWD) so reboots/package installs work
  3. reconnects with the key to prove that it works
"""
from __future__ import annotations

import re
import tempfile
from pathlib import Path

from benchlab.inventory import Host, ensure_controller_key

_SAFE_USER = re.compile(r"^[a-z_][a-z0-9_.-]{0,31}$", re.I)


def onboard_with_password(host: Host, password: str, *, install_sudoers: bool = True) -> None:
    from fabric import Config, Connection

    from benchlab.remote import get_worker

    if host.os != "linux":
        raise NotImplementedError("Windows onboarding arrives in phase 2; see README "
                                  "'Preparing a Windows worker' to install the key by hand")
    if not _SAFE_USER.match(host.user):
        raise ValueError(f"refusing unusual username {host.user!r}")
    pub = Path(f"{ensure_controller_key()}.pub").read_text().strip()

    cfg = Config(overrides={"sudo": {"password": password}})
    with Connection(host.address, user=host.user, port=host.port, config=cfg, connect_timeout=10,
                    connect_kwargs={"password": password, "look_for_keys": False,
                                    "allow_agent": False}) as c:
        c.run("umask 077; mkdir -p ~/.ssh; touch ~/.ssh/authorized_keys", hide=True)
        c.run(f"grep -qxF '{pub}' ~/.ssh/authorized_keys || echo '{pub}' >> ~/.ssh/authorized_keys",
              hide=True)

        if install_sudoers:
            rule = f"# installed by benchlab controller\n{host.user} ALL=(ALL) NOPASSWD: ALL\n"
            with tempfile.NamedTemporaryFile("w", suffix=".sudoers", delete=False) as f:
                f.write(rule)
            # mktemp gives a fresh 0600 file owned by this user, so nobody else can swap its
            # contents between the visudo check and the install (a fixed /tmp path could be).
            tmp = c.run("mktemp", hide=True).stdout.strip()
            try:
                c.put(f.name, tmp)
                c.sudo(f"visudo -cf {tmp}", hide=True)
                c.sudo(f"install -m 0440 -o root -g root {tmp} /etc/sudoers.d/benchlab", hide=True)
            finally:
                Path(f.name).unlink()
                c.run(f"rm -f {tmp}", hide=True, warn=True)

    with get_worker(host) as w:        # prove key auth (and sudo) work before calling it done
        w.run("true")
        if install_sudoers:
            w.sudo("true")
