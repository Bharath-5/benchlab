"""LinuxWorker: bash over SSH, using fabric (paramiko underneath).

Authentication uses the controller key installed during onboarding. Administrator commands use
`sudo -n` (never prompts), relying on the NOPASSWD drop-in that onboarding installs.
"""
from __future__ import annotations

import posixpath
import shlex
from functools import cached_property
from pathlib import Path

from fabric import Connection

from benchlab.inventory import CONTROLLER_KEY, PROJECT_ROOT, Host
from benchlab.remote.base import CmdResult, RemoteError, Worker

SYSPREP = PROJECT_ROOT / "scripts" / "sysprep.sh"

# Linux-only helper used by suites that build from source: package manager -> install command.
_INSTALL_CMD = {
    "apt-get": "DEBIAN_FRONTEND=noninteractive apt-get update -q && "
               "DEBIAN_FRONTEND=noninteractive apt-get install -y -q {names}",
    "pacman": "pacman -S --needed --noconfirm {names}",
    "dnf": "dnf install -y {names}",
    "zypper": "zypper --non-interactive install {names}",
}


# Device facts, best effort: every probe may be missing on a minimal system.
LINUX_FACTS = r"""
m=$(tr -d '\0' < /proc/device-tree/model 2>/dev/null)
[ -z "$m" ] && m="$(cat /sys/class/dmi/id/sys_vendor 2>/dev/null) $(cat /sys/class/dmi/id/product_name 2>/dev/null)"
echo "Model=$m"
. /etc/os-release 2>/dev/null; echo "OS=${PRETTY_NAME:-$(uname -s)}"
echo "Kernel=$(uname -r)"
c=$(LC_ALL=C lscpu 2>/dev/null | sed -n 's/^Model name:[[:space:]]*//p' | head -1)
[ -z "$c" ] && c=$(sed -n 's/^\(model name\|Model\|Hardware\)[[:space:]]*:[[:space:]]*//p' /proc/cpuinfo | head -1)
echo "CPU=$c ($(nproc) threads)"
g=$(lspci 2>/dev/null | grep -Ei 'vga|3d|display' | sed 's/^[^ ]* [^:]*: //' | paste -sd ';' | sed 's/;/; /g')
d=$(for x in /sys/class/drm/card[0-9]/device/driver; do [ -e "$x" ] && basename "$(readlink -f "$x")"; done | sort -u | tr '\n' ' ')
echo "GPU=${g:-$d}"
v=$(glxinfo -B 2>/dev/null | sed -n 's/^OpenGL version string: //p' | head -1)
[ -z "$v" ] && v=$( (dpkg-query -W -f='Mesa ${Version}' libgl1-mesa-dri || rpm -q --qf 'Mesa %{VERSION}' mesa-dri-drivers || pacman -Q mesa) 2>/dev/null | head -1)
echo "Driver=${v:-$d}"
echo "RAM=$(awk '/MemTotal/ {printf "%.1f GB", $2/1048576}' /proc/meminfo)"
"""


def q(s: str) -> str:
    """Shell-quote one argument."""
    return shlex.quote(s)


class LinuxWorker(Worker):
    _FACTS_SCRIPT = LINUX_FACTS
    def __init__(self, host: Host, key: Path = CONTROLLER_KEY):
        super().__init__(host)
        self.key = key
        self._conn: Connection | None = None

    # ------------------------------------------------------------------ connection
    @property
    def conn(self) -> Connection:
        if self._conn is None:
            self._conn = Connection(
                self.host.address, user=self.host.user, port=self.host.port, connect_timeout=10,
                connect_kwargs={"key_filename": str(self.key), "look_for_keys": False,
                                "allow_agent": False},
            )
        return self._conn

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    # ------------------------------------------------------------------ commands
    def run(self, cmd: str, *, timeout: float | None = None, check: bool = True) -> CmdResult:
        r = self.conn.run(cmd, hide=True, warn=True, timeout=timeout, in_stream=False)
        res = CmdResult(r.stdout, r.stderr, r.exited)
        self._log_result(cmd, res)
        if check and not res.ok:
            raise RemoteError(f"[{self.host.hostname}] `{cmd}` exited {res.exit_code}:\n"
                              f"{res.stderr or res.stdout}")
        return res

    def sudo(self, cmd: str, *, timeout: float | None = None, check: bool = True) -> CmdResult:
        return self.run(f"sudo -n bash -c {q(cmd)}", timeout=timeout, check=check)

    def run_pass(self, cmd: str, cwd: str, *, timeout: float) -> int:
        # `timeout` kills a hung benchmark; the SSH-level timeout is a little longer as a backstop.
        r = self.run(f"mkdir -p {q(cwd)} && cd {q(cwd)} && "
                     f"timeout --kill-after=30 {int(timeout)} bash -c {q(cmd)} > stdout.log 2>&1",
                     timeout=timeout + 120, check=False)
        return r.exit_code

    # ------------------------------------------------------------------ files
    def join(self, *parts: str) -> str:
        return posixpath.join(*parts)

    def put(self, local: Path | str, remote: str) -> None:
        self.conn.put(str(local), remote)

    def get(self, remote: str, local: Path | str) -> None:
        Path(local).parent.mkdir(parents=True, exist_ok=True)
        self.conn.get(remote, str(local))

    def exists(self, remote_path: str) -> bool:
        return self.run(f"test -e {q(remote_path)}", check=False).ok

    def is_dir(self, remote_path: str) -> bool:
        return self.run(f"test -d {q(remote_path)}", check=False).ok

    def make_dir(self, remote_path: str) -> None:
        self.run(f"mkdir -p {q(remote_path)}")

    def remove(self, remote_path: str) -> None:
        self.run(f"rm -rf {q(remote_path)}")

    def _archive_dir(self, remote_dir: str) -> str:
        archive = self.run("mktemp /tmp/benchlab-fetch-XXXXXX.tar.gz").stdout.strip()
        self.run(f"tar -C {q(remote_dir)} -czf {q(archive)} .", timeout=600)
        return archive

    def _extract_archive(self, archive: str, remote_dir: str) -> None:
        self.run(f"tar -xzf {q(archive)} -C {q(remote_dir)}", timeout=1800)

    @cached_property
    def workdir(self) -> str:
        home = self.run('printf %s "$HOME"').stdout
        wd = posixpath.join(home, "benchlab")
        self.make_dir(wd)
        return wd

    # ------------------------------------------------------------------ system
    def boot_id(self) -> str:
        return self.run("cat /proc/sys/kernel/random/boot_id").stdout.strip()

    def now(self) -> float:
        return float(self.run("date +%s.%N").stdout.strip())

    def system_logs(self, since: float) -> dict[str, str]:
        ts = int(since)
        commands = {
            "journal.log": f"journalctl --no-pager -o short-iso --since @{ts}",
            "kernel.log": f"journalctl --no-pager -o short-iso -k --since @{ts} || dmesg -T",
        }
        out = {}
        for name, cmd in commands.items():
            r = self.sudo(cmd, check=False, timeout=120)
            out[name] = r.stdout or r.stderr
        return out

    def sysinfo(self) -> str:
        commands = [
            "hostname", "uname -a", "cat /etc/os-release",
            "cat /proc/device-tree/model 2>/dev/null; echo",
            "lscpu 2>/dev/null || cat /proc/cpuinfo", "free -h", "df -h /",
            "lspci -nn 2>/dev/null | grep -Ei 'vga|3d|display' || true",
            'for d in /sys/class/drm/card*/device/uevent; do echo "$d"; cat "$d"; done',
            'for f in /sys/class/drm/card*-*/status; do echo "$f: $(cat $f)"; done',
            "cat /proc/cmdline",
        ]
        parts = []
        for c in commands:
            r = self.run(c, check=False)
            parts.append(f"$ {c}\n{(r.stdout or r.stderr).rstrip()}\n")
        return "\n".join(parts)

    def _launch_sysprep(self) -> None:
        remote = posixpath.join(self.workdir, "sysprep.sh")
        self.put(SYSPREP, remote)
        # setsid + nohup: the reboot must survive our SSH session closing.
        self.sudo(f"setsid nohup bash {q(remote)} >/dev/null 2>&1 < /dev/null &")

    # ------------------------------------------------------------------ Linux-only helpers
    @cached_property
    def pkg_manager(self) -> str:
        for pm in _INSTALL_CMD:
            if self.run(f"command -v {pm}", check=False).ok:
                return pm
        raise RemoteError(f"[{self.host.hostname}] no supported package manager "
                          f"({', '.join(_INSTALL_CMD)})")

    def install_packages(self, pkgs: dict[str, list[str]]) -> None:
        """Install distro packages. `pkgs` maps package manager -> names, e.g.
        {"apt-get": ["git"], "pacman": ["git"]}; the entry for this machine is used."""
        names = " ".join(q(p) for p in pkgs.get(self.pkg_manager, []))
        if not names:
            raise RemoteError(f"no package list for {self.pkg_manager}")
        self.sudo(_INSTALL_CMD[self.pkg_manager].format(names=names), timeout=1800)
