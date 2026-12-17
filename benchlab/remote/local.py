"""LocalWorker: a pretend worker that runs on the controller itself.

Used for dry runs and the framework's own integration tests. Inventory entries with `os: local`
run commands in a private directory (`extra.workdir`) instead of over SSH, and a "reboot" just
rotates the boot id. Nothing outside that directory is touched.
"""
from __future__ import annotations

import os
import posixpath
import shlex
import shutil
import subprocess
import tempfile
import time
import uuid
from pathlib import Path

from benchlab.inventory import Host
from benchlab.remote.base import CmdResult, RemoteError, Worker
from benchlab.remote.linux import LINUX_FACTS


class LocalWorker(Worker):
    _FACTS_SCRIPT = LINUX_FACTS               # describes the controller itself
    def __init__(self, host: Host):
        super().__init__(host)
        default = Path(tempfile.gettempdir()) / "benchlab-local" / host.hostname
        self.root = Path(host.extra.get("workdir") or default)
        self.workdir = str(self.root / "benchlab")
        Path(self.workdir).mkdir(parents=True, exist_ok=True)
        self._boot = self.root / "boot_id"
        if not self._boot.exists():
            self._boot.write_text(uuid.uuid4().hex)

    # ------------------------------------------------------------------ commands
    def run(self, cmd: str, *, timeout: float | None = None, check: bool = True) -> CmdResult:
        try:
            p = subprocess.run(["bash", "-c", cmd], capture_output=True, text=True,
                               timeout=timeout, cwd=self.root)
            res = CmdResult(p.stdout, p.stderr, p.returncode)
        except subprocess.TimeoutExpired:
            res = CmdResult("", "timeout", 124)
        self._log_result(cmd, res)
        if check and not res.ok:
            raise RemoteError(f"[{self.host.hostname}] `{cmd}` exited {res.exit_code}:\n"
                              f"{res.stderr or res.stdout}")
        return res

    def sudo(self, cmd: str, *, timeout: float | None = None, check: bool = True) -> CmdResult:
        return self.run(cmd, timeout=timeout, check=check)      # never escalates

    def run_pass(self, cmd: str, cwd: str, *, timeout: float) -> int:
        q = shlex.quote(cwd)
        return self.run(f"mkdir -p {q} && cd {q} && bash -c {shlex.quote(cmd)} > stdout.log 2>&1",
                        timeout=timeout, check=False).exit_code

    # ------------------------------------------------------------------ files
    def join(self, *parts: str) -> str:
        return posixpath.join(*parts)

    def put(self, local, remote: str) -> None:
        shutil.copy(local, remote)

    def get(self, remote: str, local) -> None:
        Path(local).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(remote, local)

    def exists(self, remote_path: str) -> bool:
        return Path(remote_path).exists()

    def is_dir(self, remote_path: str) -> bool:
        return Path(remote_path).is_dir()

    def make_dir(self, remote_path: str) -> None:
        Path(remote_path).mkdir(parents=True, exist_ok=True)

    def remove(self, remote_path: str) -> None:
        p = Path(remote_path)
        if p.is_dir() and not p.is_symlink():
            shutil.rmtree(p)
        else:
            p.unlink(missing_ok=True)

    def _archive_dir(self, remote_dir: str) -> str:
        fd, archive = tempfile.mkstemp(suffix=".tar.gz")
        os.close(fd)
        self.run(f"tar -C {shlex.quote(remote_dir)} -czf {shlex.quote(archive)} .")
        return archive

    def _extract_archive(self, archive: str, remote_dir: str) -> None:
        self.run(f"tar -xzf {shlex.quote(archive)} -C {shlex.quote(remote_dir)}")

    # ------------------------------------------------------------------ system
    def boot_id(self) -> str:
        return self._boot.read_text()

    def reboot_and_wait(self, **_) -> tuple[str, str]:
        old = self.boot_id()
        self._boot.write_text(uuid.uuid4().hex)
        return old, self.boot_id()

    def _launch_sysprep(self) -> None:  # unused: reboot_and_wait is overridden
        pass

    def now(self) -> float:
        return time.time()

    def system_logs(self, since: float) -> dict[str, str]:
        return {"journal.log": f"(local worker: no system log; window started {since:.0f})\n"}

    def facts(self) -> dict[str, str]:
        """extra.facts in the inventory wins (demos, screenshots); else the controller's own."""
        return dict(self.host.extra.get("facts") or {}) or super().facts()

    def sysinfo(self) -> str:
        return f"local worker {self.host.hostname}\n" + self.run("uname -a", check=False).stdout

    def reachable(self) -> bool:
        return True

    def close(self) -> None:
        pass

    # Linux-only helper some suites call; nothing to install for a fake worker.
    def install_packages(self, pkgs) -> None:
        pass
