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
        self._log_result(cmd, res)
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

    def _archive_dir(self, remote_dir: str) -> str:
        archive = self.run("mktemp /tmp/benchlab-fetch-XXXXXX.tar.gz").stdout.strip()
        self.run(f"tar -C {shlex.quote(remote_dir)} -czf {archive} .", timeout=600)
        return archive

    def run_pass(self, cmd: str, cwd: str, *, timeout: float) -> int:
        q = shlex.quote(cwd)
        r = self.run(f"mkdir -p {q} && cd {q} && "
                     f"timeout --kill-after=30 {int(timeout)} bash -c {shlex.quote(cmd)} "
                     f"> stdout.log 2>&1", timeout=timeout + 120, check=False)
        return r.exit_code

    def is_dir(self, remote_path: str) -> bool:
        return self.run(f"test -d {shlex.quote(remote_path)}", check=False).ok

    def _remove(self, remote_path: str) -> None:
        self.run(f"rm -f {shlex.quote(remote_path)}", check=False)

    def now(self) -> float:
        return float(self.run("date +%s.%N").stdout.strip())

    def system_logs(self, since: float) -> dict[str, str]:
        ts = int(since)
        logs = {
            "journal.log": f"journalctl --no-pager -o short-iso --since @{ts}",
            "kernel.log": f"journalctl --no-pager -o short-iso -k --since @{ts} || dmesg -T",
        }
        out = {}
        for name, cmd in logs.items():
            r = self.sudo(cmd, check=False, timeout=120)
            out[name] = r.stdout or r.stderr
        return out

    def sysinfo(self) -> str:
        cmds = [
            "hostname", "uname -a", "cat /etc/os-release",
            "cat /proc/device-tree/model 2>/dev/null; echo",
            "lscpu 2>/dev/null || cat /proc/cpuinfo", "free -h", "df -h /",
            "lspci -nn 2>/dev/null | grep -Ei 'vga|3d|display' || true",
            "for d in /sys/class/drm/card*/device/uevent; do echo \"$d\"; cat \"$d\"; done",
            "for f in /sys/class/drm/card*-*/status; do echo \"$f: $(cat $f)\"; done",
            "cat /proc/cmdline",
        ]
        parts = []
        for c in cmds:
            r = self.run(c, check=False)
            parts.append(f"$ {c}\n{(r.stdout or r.stderr).rstrip()}\n")
        return "\n".join(parts)

    def _launch_sysprep(self) -> None:
        remote = posixpath.join(self.workdir, "sysprep.sh")
        self.put(SYSPREP, remote)
        # setsid + nohup so the reboot survives our SSH session closing.
        self.sudo(f"setsid nohup bash {shlex.quote(remote)} >/dev/null 2>&1 < /dev/null &")
