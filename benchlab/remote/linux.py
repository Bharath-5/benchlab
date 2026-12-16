"""Linux worker over SSH (fabric)."""
from __future__ import annotations

import posixpath
import shlex
from functools import cached_property
from pathlib import Path

from fabric import Connection

from benchlab.inventory import CONTROLLER_KEY, PROJECT_ROOT, Host
from benchlab.remote.base import CmdResult, RemoteError, Worker

SYSPREP = PROJECT_ROOT / "scripts" / "sysprep.sh"


class LinuxWorker(Worker):
    def __init__(self, host: Host, key: Path = CONTROLLER_KEY):
        super().__init__(host)
        self.key = key
        self._conn: Connection | None = None

    @property
    def conn(self) -> Connection:
        if self._conn is None:
            self._conn = Connection(
                self.host.address, user=self.host.user, port=self.host.port,
                connect_timeout=10,
                connect_kwargs={"key_filename": str(self.key), "look_for_keys": False,
                                "allow_agent": False},
            )
        return self._conn

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    # --- primitives -------------------------------------------------------
    def run(self, cmd: str, *, timeout: float | None = None, check: bool = True) -> CmdResult:
        r = self.conn.run(cmd, hide=True, warn=True, timeout=timeout, in_stream=False)
        res = CmdResult(r.stdout, r.stderr, r.exited)
        if check and not res.ok:
            raise RemoteError(f"[{self.host.hostname}] `{cmd}` exited {res.exit_code}:\n"
                              f"{res.stderr or res.stdout}")
        return res

    def sudo(self, cmd: str, *, timeout: float | None = None, check: bool = True) -> CmdResult:
        # -n: never prompt; onboarding installs a NOPASSWD drop-in.
        return self.run(f"sudo -n bash -c {shlex.quote(cmd)}", timeout=timeout, check=check)

    def put(self, local: Path | str, remote: str) -> None:
        self.conn.put(str(local), remote)

    def get(self, remote: str, local: Path | str) -> None:
        Path(local).parent.mkdir(parents=True, exist_ok=True)
        self.conn.get(remote, str(local))

    def join(self, *parts: str) -> str:
        return posixpath.join(*parts)

    def boot_id(self) -> str:
        return self.run("cat /proc/sys/kernel/random/boot_id").stdout.strip()

    # --- helpers ----------------------------------------------------------
    @cached_property
    def workdir(self) -> str:
        home = self.run("printf %s \"$HOME\"").stdout
        wd = posixpath.join(home, "benchlab")
        self.run(f"mkdir -p {shlex.quote(wd)}")
        return wd

    @cached_property
    def pkg_manager(self) -> str:
        for pm in ("apt-get", "pacman", "dnf", "zypper"):
            if self.run(f"command -v {pm}", check=False).ok:
                return pm
        raise RemoteError(f"[{self.host.hostname}] no supported package manager found")

    def install_packages(self, pkgs: dict[str, list[str]]) -> None:
        """pkgs maps package manager -> package list, e.g. {"apt-get": [...], "pacman": [...]}."""
        names = " ".join(shlex.quote(p) for p in pkgs.get(self.pkg_manager, []))
        if not names:
            raise RemoteError(f"no package list for {self.pkg_manager}")
        cmd = {
            "apt-get": f"DEBIAN_FRONTEND=noninteractive apt-get update -q && "
                       f"DEBIAN_FRONTEND=noninteractive apt-get install -y -q {names}",
            "pacman": f"pacman -S --needed --noconfirm {names}",
            "dnf": f"dnf install -y {names}",
            "zypper": f"zypper --non-interactive install {names}",
        }[self.pkg_manager]
        self.sudo(cmd, timeout=1800)

    def exists(self, path: str) -> bool:
        return self.run(f"test -e {shlex.quote(path)}", check=False).ok

    def _launch_sysprep(self) -> None:
        remote = posixpath.join(self.workdir, "sysprep.sh")
        self.put(SYSPREP, remote)
        # setsid + nohup so the reboot survives our SSH session closing.
        self.sudo(f"setsid nohup bash {shlex.quote(remote)} >/dev/null 2>&1 < /dev/null &")
