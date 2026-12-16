"""One-time onboarding of a worker using its password.

The password is used for this one session only and is never stored.

Linux:   installs the controller key in ~/.ssh/authorized_keys and, optionally,
         /etc/sudoers.d/benchlab (NOPASSWD) so reboots and package installs work.
Windows: checks the account is a local administrator, adds the key to
         C:\\ProgramData\\ssh\\administrators_authorized_keys (the file OpenSSH reads for
         admins) and locks that file down to Administrators + SYSTEM.
Both:    reconnects with the key to prove it works.
"""
from __future__ import annotations

import re
import tempfile
from pathlib import Path

from benchlab.inventory import Host, ensure_controller_key

_SAFE_USER = re.compile(r"^[a-z_][a-z0-9_.-]{0,31}$", re.I)

# Built-in SIDs instead of group names, which are translated on non-English Windows.
WINDOWS_ADD_KEY = """
$admin = [Security.Principal.WindowsBuiltInRole]::Administrator
if (-not ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole($admin)) {{
    [Console]::Error.WriteLine('this account is not a local administrator')
    exit 3
}}
$file = Join-Path $env:ProgramData 'ssh\\administrators_authorized_keys'
$key = {key}
if (Test-Path -LiteralPath $file) {{
    $text = Get-Content -LiteralPath $file -Raw
    if ($text -and -not $text.EndsWith("`n")) {{ Add-Content -LiteralPath $file -Value '' -Encoding ascii }}
    $present = (Get-Content -LiteralPath $file) -contains $key
}} else {{ $present = $false }}
if (-not $present) {{ Add-Content -LiteralPath $file -Value $key -Encoding ascii }}
icacls.exe $file /inheritance:r /grant '*S-1-5-32-544:F' /grant '*S-1-5-18:F' | Out-Null
"""


def onboard_with_password(host: Host, password: str, *, install_sudoers: bool = True) -> None:
    from fabric import Config, Connection

    from benchlab.remote import get_worker

    pub = Path(f"{ensure_controller_key()}.pub").read_text().strip()
    login = {"password": password, "look_for_keys": False, "allow_agent": False}

    if host.os == "windows":
        from benchlab.remote.windows import encode_command, ps_quote
        with Connection(host.address, user=host.user, port=host.port, connect_timeout=10,
                        connect_kwargs=login) as c:
            r = c.run(encode_command(WINDOWS_ADD_KEY.format(key=ps_quote(pub))),
                      hide=True, warn=True, in_stream=False)
            if not r.ok:
                raise RuntimeError(f"installing the key failed: {r.stderr.strip() or r.stdout}")
        with get_worker(host) as w:          # prove key auth works
            w.run("$true")
        return
    if host.os != "linux":
        raise ValueError(f"cannot onboard os {host.os!r}")
    if not _SAFE_USER.match(host.user):        # the name goes into a sudoers file
        raise ValueError(f"refusing unusual username {host.user!r}")

    cfg = Config(overrides={"sudo": {"password": password}})
    with Connection(host.address, user=host.user, port=host.port, config=cfg, connect_timeout=10,
                    connect_kwargs=login) as c:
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
