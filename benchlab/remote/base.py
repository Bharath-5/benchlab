"""The Worker interface: everything the framework needs from one remote machine.

Test steps and benchmark suites only ever talk to a `Worker`, never to SSH or a shell
directly, so supporting a new OS means writing one subclass:

    LinuxWorker   remote/linux.py   bash over SSH (fabric)
    LocalWorker   remote/local.py   runs on the controller itself (dry runs, tests)
    WindowsWorker remote/windows.py PowerShell over OpenSSH

A subclass implements the abstract methods below. Reboot handling, directory download and
command logging are shared and implemented here once.
"""
from __future__ import annotations

import hashlib
import logging
import tarfile
import tempfile
import time
import uuid
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path

from benchlab import inventory
from benchlab.inventory import Host
from benchlab.net import find_ip_by_mac, mac_for_ip, port_open


@dataclass
class CmdResult:
    stdout: str
    stderr: str
    exit_code: int

    @property
    def ok(self) -> bool:
        return self.exit_code == 0


SOURCE_MARKER = ".benchlab-source"


def source_digest(path: Path) -> str:
    """Fingerprint of a file or folder tree: relative names, sizes and mtimes (fast even
    for multi-GB installers; any edit, copy-over or touch changes it)."""
    h = hashlib.sha256()
    files = [path] if path.is_file() else sorted(p for p in path.rglob("*") if not p.is_dir())
    for f in files:
        st = f.lstat()
        rel = f.name if f == path else f.relative_to(path).as_posix()
        h.update(f"{rel}\0{st.st_size}\0{st.st_mtime_ns}\n".encode())
    return h.hexdigest()


def _portable_member(ti: tarfile.TarInfo) -> tarfile.TarInfo:
    """Whole-second mtimes (GNU tar rejects some fractional pax mtimes) and no owner names."""
    ti.mtime = int(ti.mtime)
    ti.uid = ti.gid = 0
    ti.uname = ti.gname = ""
    return ti


class RemoteError(RuntimeError):
    """A remote command failed (non-zero exit with check=True) or the host misbehaved."""


class Worker(ABC):
    #: Remote base directory for everything benchlab puts on the machine (e.g. ~/benchlab).
    workdir: str

    def __init__(self, host: Host):
        self.host = host
        # Every command and its output is logged here; the pytest layer attaches a file
        # handler writing results/<session>/<host>/controller.log.
        self.log = logging.getLogger(f"benchlab.host.{host.hostname}")

    # ------------------------------------------------------------------ commands
    @abstractmethod
    def run(self, cmd: str, *, timeout: float | None = None, check: bool = True) -> CmdResult:
        """Run a shell command. With check=True a non-zero exit raises RemoteError."""

    @abstractmethod
    def sudo(self, cmd: str, *, timeout: float | None = None, check: bool = True) -> CmdResult:
        """Like run(), with administrator rights."""

    @abstractmethod
    def run_pass(self, cmd: str, cwd: str, *, timeout: float) -> int:
        """Run one benchmark pass: cwd=`cwd` (created if needed), stdout+stderr ->
        cwd/stdout.log, killed after `timeout` s. Returns the exit code; never raises on it."""

    # ------------------------------------------------------------------ files
    @abstractmethod
    def join(self, *parts: str) -> str:
        """Join remote path parts with the worker's separator."""

    @abstractmethod
    def put(self, local: Path | str, remote: str) -> None:
        """Upload one file."""

    @abstractmethod
    def get(self, remote: str, local: Path | str) -> None:
        """Download one file (creates local parent dirs)."""

    def write_text(self, remote: str, text: str) -> None:
        """Create/overwrite a small text file on the worker."""
        with tempfile.TemporaryDirectory() as d:
            local = Path(d) / "upload.txt"
            local.write_text(text)
            self.put(local, remote)

    @abstractmethod
    def exists(self, remote_path: str) -> bool: ...

    @abstractmethod
    def is_dir(self, remote_path: str) -> bool: ...

    @abstractmethod
    def make_dir(self, remote_path: str) -> None:
        """Create a directory and its parents; no error if it exists."""

    @abstractmethod
    def remove(self, remote_path: str) -> None:
        """Delete a file or a whole directory tree; no error if it doesn't exist."""

    @abstractmethod
    def _archive_dir(self, remote_dir: str) -> str:
        """Pack remote_dir into a .tar.gz on the worker and return the archive's path."""

    @abstractmethod
    def _extract_archive(self, archive: str, remote_dir: str) -> None:
        """Unpack a .tar.gz on the worker into the (existing, empty) remote_dir."""

    def read_text(self, remote: str) -> str | None:
        """Contents of a small remote text file, or None if it doesn't exist."""
        with tempfile.TemporaryDirectory() as d:
            local = Path(d) / "download.txt"
            try:
                self.get(remote, local)
            except (FileNotFoundError, OSError):
                return None
            return local.read_text(errors="replace")

    # ------------------------------------------------------------------ system
    @abstractmethod
    def boot_id(self) -> str:
        """A value that changes on every boot."""

    @abstractmethod
    def now(self) -> float:
        """The worker's clock in epoch seconds (used to slice system logs)."""

    @abstractmethod
    def system_logs(self, since: float) -> dict[str, str]:
        """{filename: text} of OS logs written since `since` (journal, kernel, event log...)."""

    @abstractmethod
    def sysinfo(self) -> str:
        """Human-readable hardware / OS / driver snapshot."""

    def facts(self) -> dict[str, str]:
        """Short device description for the summary: Model, OS, Kernel, CPU, GPU, Driver,
        RAM (whichever can be found). Subclasses provide `_FACTS_SCRIPT`, printing key=value."""
        r = self.run(self._FACTS_SCRIPT, check=False, timeout=60)
        out = {}
        for line in r.stdout.splitlines():
            k, sep, v = line.partition("=")
            if sep and k.strip() and v.strip():
                out[k.strip()] = " ".join(v.split())
        return out

    _FACTS_SCRIPT = "true"

    @abstractmethod
    def _launch_sysprep(self) -> None:
        """Upload the sysprep script and start it detached. It reboots the machine once."""

    @abstractmethod
    def close(self) -> None:
        """Drop the connection; the next call reconnects."""

    # ------------------------------------------------------------------ shared logic
    def reachable(self) -> bool:
        """SSH port answers - at the inventory address, or at a new one found by MAC."""
        return port_open(self.host.address, self.host.port, timeout=5) or self.relocate()

    def relocate(self) -> bool:
        """Find this host again by its MAC after a DHCP change. True if the IP changed.

        Updates self.host.ip (all later connections use it) and hosts.yaml (so the next
        session starts at the right address). Needs host.mac and the host on the same LAN
        segment; searches host.extra['subnet'] if set, else the /24 of the last known IP.
        """
        if not self.host.mac or not self.host.ip:
            return False
        subnet = self.host.extra.get("subnet") or f"{self.host.ip}/24"
        new_ip = find_ip_by_mac(self.host.mac, subnet, self.host.port, previous=self.host.ip)
        if not new_ip or new_ip == self.host.ip:
            return False
        self.log.warning("%s moved %s -> %s (found by MAC %s)", self.host.hostname,
                         self.host.ip, new_ip, self.host.mac)
        self.close()
        self.host.ip = new_ip
        try:
            inventory.update(self.host.hostname, ip=new_ip)
        except OSError as e:
            self.log.warning("could not save new ip to the inventory: %s", e)
        return True

    def is_expected_machine(self) -> bool:
        """False if the ARP table says the machine at our address has a different MAC
        (someone else got our old IP). Unknown MACs are given the benefit of the doubt."""
        seen = mac_for_ip(self.host.address)
        return not (self.host.mac and seen and seen != self.host.mac)

    def fetch_dir(self, remote_dir: str, local_dir: Path | str) -> Path:
        """Download a whole remote directory tree into local_dir (one archive, one transfer)."""
        local_dir = Path(local_dir)
        local_dir.mkdir(parents=True, exist_ok=True)
        archive = self._archive_dir(remote_dir)
        tmp = local_dir.with_name(local_dir.name + ".tar.gz")
        try:
            self.get(archive, tmp)
            with tarfile.open(tmp) as tf:
                tf.extractall(local_dir, filter="data")   # refuses ../ and absolute paths
        finally:
            tmp.unlink(missing_ok=True)
            self.remove(archive)
        return local_dir

    def put_dir(self, local: Path | str, remote_dir: str) -> bool:
        """Copy a controller folder (or a single file) to `remote_dir` on the worker.

        One .tar.gz, one transfer, unpacked on the worker; `remote_dir` is replaced. A
        fingerprint of the source (names, sizes, modification times) is kept in
        `remote_dir/.benchlab-source`, so an unchanged source is not sent again.
        Returns True if it copied, False if the worker already had this exact source.
        """
        local = Path(local).expanduser()
        if not local.exists():
            raise FileNotFoundError(f"benchmark source not found on the controller: {local}")
        digest = source_digest(local)
        marker = self.join(remote_dir, SOURCE_MARKER)
        if (self.read_text(marker) or "").strip() == digest:
            self.log.info("%s already on %s (unchanged)", local, self.host.hostname)
            return False
        remote_archive = self.join(self.workdir, f"upload-{uuid.uuid4().hex[:8]}.tar.gz")
        with tempfile.TemporaryDirectory() as d:
            archive = Path(d) / "upload.tar.gz"
            with tarfile.open(archive, "w:gz") as tf:
                for child in (sorted(local.iterdir()) if local.is_dir() else [local]):
                    tf.add(child, arcname=child.name, filter=_portable_member)
            self.log.info("copying %s (%.1f MB packed) to %s:%s", local,
                          archive.stat().st_size / 1e6, self.host.hostname, remote_dir)
            self.put(archive, remote_archive)
        try:
            self.remove(remote_dir)
            self.make_dir(remote_dir)
            self._extract_archive(remote_archive, remote_dir)
        finally:
            self.remove(remote_archive)
        self.write_text(marker, digest + "\n")
        return True

    def reboot_and_wait(self, *, down_timeout: float = 180, up_timeout: float = 900,
                        poll: float = 5, relocate_after: float = 60,
                        relocate_every: float = 30) -> tuple[str, str]:
        """Run sysprep (one reboot) and wait until the machine is back with a NEW boot id.

        1. remember boot id   2. start sysprep detached   3. wait for SSH port to close
        4. wait for the port to open AND the boot id to differ.
        A fast reboot missed in step 3 is still caught by the boot-id check in step 4.
        If it isn't back `relocate_after` s into step 4, look for it by MAC every
        `relocate_every` s, in case DHCP gave it a new IP (see relocate()).
        Returns (old_boot_id, new_boot_id).
        """
        old = self.boot_id()
        self._launch_sysprep()
        self.close()

        deadline = time.monotonic() + down_timeout
        while time.monotonic() < deadline and self._port_open():
            time.sleep(poll)

        deadline = time.monotonic() + up_timeout
        next_relocate = time.monotonic() + relocate_after
        last_err: Exception | None = None
        while time.monotonic() < deadline:
            time.sleep(poll)
            if time.monotonic() >= next_relocate:
                next_relocate = time.monotonic() + relocate_every
                self.relocate()
            if not self._port_open():
                continue
            try:
                new = self.boot_id()
            except Exception as e:  # noqa: BLE001 - sshd can be listening but not ready yet
                last_err = e
                self.close()
                continue
            if new != old and self.is_expected_machine():
                return old, new
        raise RemoteError(f"{self.host.hostname} did not come back with a new boot id "
                          f"within {up_timeout}s (last error: {last_err})")

    def _port_open(self, timeout: float = 2) -> bool:
        return port_open(self.host.address, self.host.port, timeout)

    def _log_result(self, cmd: str, res: CmdResult) -> None:
        """Subclasses call this from run() so controller.log records every command."""
        self.log.debug("$ %s\n[exit %s]\n%s%s", cmd, res.exit_code, res.stdout,
                       f"[stderr]\n{res.stderr}" if res.stderr else "")

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
