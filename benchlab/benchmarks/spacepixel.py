"""SpacePixel - GPU speed and driver checks (https://github.com/Bharath-5/spacepixel).

One program for Vulkan, OpenCL, Direct3D 11 and Direct3D 12. Two modes are used here:

    bench   speed of each kind of GPU work (fill rate, compute, copies...) with one API.
            Needs no window. Every output is checked, so a wrong result fails the run.
    check   every test and a short stress run on every GPU and API of the worker. Known
            faults of a driver are counted, a new failure fails the run.

The controller downloads the release once, checks its SHA-256 and copies it to the workers,
so workers need no internet access. Builds exist for Linux x64 (glibc 2.38 or newer: Ubuntu
24.04, Debian 13...) and Windows x64, x86 and arm64. There is none for Linux on Arm.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import tempfile
import urllib.request
from pathlib import Path

from benchlab.benchmarks import register_suite
from benchlab.benchmarks.base import Benchmark
from benchlab.parsers import Metrics
from benchlab.remote import Worker
from benchlab.remote.base import RemoteError
from benchlab.remote.windows import ps_quote

VERSION = "1.0.1"
URL = f"https://github.com/Bharath-5/spacepixel/releases/download/v{VERSION}/"
# (os, machine as the worker reports it) -> (release file, its SHA-256 from SHA256SUMS.txt)
BUILDS = {
    ("linux", "x86_64"): (f"SpacePixel-{VERSION}-linux-x64.tar.gz",
                          "f4a84c5a9ff8d68dce0f60338b012546d8ba251b444cd01b94d89aaf7f368933"),
    ("windows", "amd64"): (f"SpacePixel-{VERSION}-windows-x64.zip",
                           "85efbde465d52f0d0d503f766556e4e8c53c5d4fd5b51111caa57327436d8198"),
    ("windows", "x86"): (f"SpacePixel-{VERSION}-windows-x86.zip",
                         "ea44bf6c31a8965e98e76bd69f266dd937a0a88aaa880e356638bad8865e8ccf"),
    ("windows", "arm64"): (f"SpacePixel-{VERSION}-windows-arm64.zip",
                           "283c799491871540d649fcedb03928dba7873319450c07f5343daf5996334b0b"),
}
CACHE = Path(os.environ.get("BENCHLAB_CACHE", Path.home() / ".cache" / "benchlab"))

# The Vulkan and OpenCL loaders (small libraries that find the drivers), not the drivers.
LOADERS = {
    "apt-get": ["libvulkan1", "ocl-icd-libopencl1"],
    "pacman": ["vulkan-icd-loader", "ocl-icd"],
    "dnf": ["vulkan-loader", "ocl-icd"],
    "zypper": ["libvulkan1", "libOpenCL1"],
}
APIS = {"vulkan": ("linux", "windows", "local"), "opencl": ("linux", "windows", "local"),
        "d3d11": ("windows",), "d3d12": ("windows",)}
# Drivers that run on the CPU. SpacePixel falls back to them if a machine has no GPU driver.
SOFTWARE = re.compile(r"llvmpipe|lavapipe|basic render|\bwarp\b|portable computing language|\bpocl\b", re.I)


def download(name: str, sha256: str, url: str | None = None) -> Path:
    """The release file in the controller's cache, downloaded if it isn't there yet."""
    dest = CACHE / "spacepixel" / name
    if dest.exists() and hashlib.sha256(dest.read_bytes()).hexdigest() == sha256:
        return dest
    with urllib.request.urlopen(url or URL + name, timeout=60) as r:
        data = r.read()
    if (got := hashlib.sha256(data).hexdigest()) != sha256:
        raise RuntimeError(f"{name}: wrong checksum after the download ({got}); not used")
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=dest.parent)       # several hosts may download at once
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    os.replace(tmp, dest)
    return dest


class BenchParser:
    """results.json of --bench -> {"Fill rate (Gpixel/s)": 4.4532, ...}; skipped work is left out."""

    def parse(self, text: str) -> Metrics:
        try:
            items = json.loads(text)["bench"]
            return {f"{b['name']} ({b['unit']})": float(b["rate"]) for b in items if b["rate"] > 0}
        except (ValueError, KeyError, TypeError):
            return {}


class CheckParser:
    """The verdict table of --quick -> counts per API, added up over the worker's GPUs."""
    LINE = re.compile(r"^(?:OK|KNOWN|PROBLEM|STOPPED)\s+(?P<api>Vulkan|OpenCL|Direct3D 1[12])\s.*?, Tests: "
                      r"(?P<passed>\d+) passed, (?:(?P<new>\d+) new failures?|no new failures)"
                      r"(?:, (?P<known>\d+) known faults?)?, (?P<skipped>\d+) skipped", re.M)
    KINDS = {"passed": "tests passed", "known": "known faults", "new": "new failures",
             "skipped": "tests skipped"}

    def parse(self, text: str) -> Metrics:
        out: Metrics = {}
        for m in self.LINE.finditer(text.partition("= QUICK CHECK =")[2]):
            for group, label in self.KINDS.items():
                key = f"{m['api']} {label}"
                out[key] = out.get(key, 0.0) + float(m[group] or 0)
        return out


@register_suite("spacepixel")
class SpacePixel(Benchmark):
    def __init__(self, name: str = "spacepixel", mode: str = "bench", api: str | None = None,
                 device: str | None = None):
        """api: bench defaults to vulkan, check to all. device: part of a GPU's name (or "warp",
        "lavapipe"); by default bench takes the dedicated GPU, and check takes every GPU."""
        super().__init__(name, mode=mode, api=api, device=device)
        if mode not in ("bench", "check"):
            raise ValueError(f"{name}: mode must be bench or check, not {mode!r}")
        if mode == "bench":
            api = api or "vulkan"
        if api is not None and api not in APIS:
            raise ValueError(f"{name}: unknown api {api!r} (use {', '.join(APIS)})")
        self.mode, self.api, self.device = mode, api, None if device is None else str(device)
        self.os_support = APIS[api] if api else ("linux", "windows", "local")
        self.parser = BenchParser() if mode == "bench" else CheckParser()
        self.result_file = "results.json" if mode == "bench" else "stdout.log"

    # --- paths ---------------------------------------------------------------
    def src_dir(self, w: Worker) -> str:
        return w.join(w.workdir, "src", self.suite)

    def _exe(self, w: Worker) -> str:
        return w.join(self.suite_dir(w), "spacepixel.exe" if w.host.os == "windows" else "spacepixel")

    # --- lifecycle -----------------------------------------------------------
    def _build(self, w: Worker) -> tuple[str, str]:
        if w.host.os == "windows":        # W6432: the real one, if this PowerShell is a 32-bit one
            cmd = "if ($env:PROCESSOR_ARCHITEW6432) { $env:PROCESSOR_ARCHITEW6432 } else { $env:PROCESSOR_ARCHITECTURE }"
            key = ("windows", w.run(cmd).stdout.strip().lower())
        else:
            key = ("linux", w.run("uname -m").stdout.strip())
        if key not in BUILDS:
            raise RemoteError(f"[{w.host.hostname}] there is no SpacePixel build for {key[0]} on {key[1]} "
                              f"(there is one for {', '.join(' '.join(k) for k in BUILDS)})")
        return BUILDS[key]

    def init(self, w: Worker) -> None:
        archive = download(*self._build(w))
        w.make_dir(w.join(w.workdir, "src"))
        if w.put_dir(archive, self.src_dir(w)):
            w.remove(self.suite_dir(w))                 # another version: install it again

    def install(self, w: Worker) -> None:
        archive, dest = w.join(self.src_dir(w), self._build(w)[0]), self.suite_dir(w)
        w.remove(dest)
        w.make_dir(dest)
        if w.host.os == "windows":                      # Windows' own tar also unpacks .zip
            w.run(f"tar.exe -xf {ps_quote(archive)} -C {ps_quote(dest)} --strip-components=1", timeout=600)
        else:
            w.run(f"tar -xzf {shlex.quote(archive)} -C {shlex.quote(dest)} --strip-components=1", timeout=600)
            if not w.run("PATH=$PATH:/sbin:/usr/sbin; l=$(ldconfig -p) && echo \"$l\" | grep -q 'libvulkan\\.so\\.1 '"
                         " && echo \"$l\" | grep -q 'libOpenCL\\.so\\.1 '", check=False).ok:
                w.install_packages(LOADERS)
        try:
            self._ask_version(w, check=True)            # fails here, and clearly, if it can't start
        except RemoteError:
            w.remove(dest)
            raise

    def _ask_version(self, w: Worker, check: bool) -> str:
        exe = self._exe(w)
        cmd = f"& {ps_quote(exe)} --version" if w.host.os == "windows" else f"{shlex.quote(exe)} --version"
        return w.run(cmd, check=check, timeout=60).stdout.strip()

    def is_installed(self, w: Worker) -> bool:
        return w.exists(self._exe(w))

    def version(self, w: Worker) -> str:
        return self._ask_version(w, check=False) or "unknown"

    def uninstall(self, w: Worker) -> None:
        w.remove(self.suite_dir(w))
        w.remove(self.src_dir(w))
        self.unregister(w)

    # --- execute -------------------------------------------------------------
    def run_command(self, w: Worker) -> str:
        args = ["--bench"] if self.mode == "bench" else ["--quick", "--allow-known"]
        if self.mode == "check" and w.host.display not in ("x11", "desktop"):
            args.append("--headless")                   # no desktop: the window tests are skipped
        if self.api:
            args += ["--api", self.api]
        if self.device:
            args += ["--device", self.device]
        args += ["--out", "out"]
        # The report folder's name has the time and the device in it; results.json needs a fixed place.
        if w.host.os == "windows":
            line = " ".join(ps_quote(a) for a in args)
            copy = ("Get-ChildItem -LiteralPath out -Recurse -Filter results.json | Select-Object -First 1 | "
                    "Copy-Item -Destination results.json\n") if self.mode == "bench" else ""
            return f"& {ps_quote(self._exe(w))} {line}\n$rc = $LASTEXITCODE\n{copy}exit $rc"
        # Mesa hides GPUs from OpenCL until their driver is named.
        env = "export RUSTICL_ENABLE=${RUSTICL_ENABLE:-iris,radeonsi,nouveau}; "
        if w.host.display == "x11":
            env += "export DISPLAY=:0 XAUTHORITY=${XAUTHORITY:-$HOME/.Xauthority}; "
        copy = "cp out/*/results.json results.json; " if self.mode == "bench" else ""
        return f"{env}{shlex.quote(self._exe(w))} {shlex.join(args)}; rc=$?; {copy}exit $rc"

    # --- results -------------------------------------------------------------
    def measured_device(self, run_dir: Path) -> str:
        try:
            return str(json.loads((run_dir / "results.json").read_text(errors="replace"))["device"])
        except (OSError, ValueError, KeyError, TypeError):
            return ""

    def parse_run(self, run_dir: Path) -> Metrics:
        device = self.measured_device(run_dir)
        if not self.device and SOFTWARE.search(device):
            raise RuntimeError(f"SpacePixel found no GPU for {self.api} and measured the CPU instead ({device}). "
                               f"Install the GPU's driver, or name the device in the benchmark's options")
        return super().parse_run(run_dir)
