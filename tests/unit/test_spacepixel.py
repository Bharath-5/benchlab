"""The spacepixel suite: parsers on real output, download, and the lifecycle with a stand-in program."""
from __future__ import annotations

import hashlib
import io
import tarfile
from pathlib import Path

import pytest

from benchlab.benchmarks import catalogue, spacepixel
from benchlab.benchmarks.spacepixel import SpacePixel, download
from benchlab.inventory import Host
from benchlab.remote.base import CmdResult, RemoteError
from benchlab.remote.local import LocalWorker
from test_windows import FakeWindows

SAMPLES = Path(__file__).parent / "samples"


# ---------------------------------------------------------------- real output
def test_parse_bench():
    m = SpacePixel(api="vulkan").parse((SAMPLES / "spacepixel_vulkan_hd530.json").read_text())
    assert m["Fill rate (Gpixel/s)"] == 4.4532 and m["New shaders compiled and used (shader/s)"] == 97.8496
    assert len(m) == 10
    m = SpacePixel(api="opencl").parse((SAMPLES / "spacepixel_opencl_hd530.json").read_text())
    assert m["Small kernels started (kkernel/s)"] == 47.4673 and len(m) == 6


def test_parse_check():
    text = (SAMPLES / "spacepixel_check_hd530.log").read_text()
    assert SpacePixel(mode="check").parse(text) == {
        "Vulkan tests passed": 242, "Vulkan known faults": 0, "Vulkan new failures": 0, "Vulkan tests skipped": 63,
        "OpenCL tests passed": 76, "OpenCL known faults": 1, "OpenCL new failures": 0, "OpenCL tests skipped": 24}


def test_check_adds_up_two_gpus_and_reads_every_verdict():
    text = """================ QUICK CHECK ================
OK       Direct3D 11  NVIDIA GeForce RTX 3050 [driver 621.47], Tests: 121 passed, no new failures, 1 skipped
PROBLEM  Direct3D 11  Intel(R) UHD Graphics [driver 31], Tests: 119 passed, 2 new failures, 1 known fault, 3 skipped, 4 not run
"""
    m = SpacePixel(mode="check").parse(text)
    assert m == {"Direct3D 11 tests passed": 240, "Direct3D 11 known faults": 1,
                 "Direct3D 11 new failures": 2, "Direct3D 11 tests skipped": 4}


@pytest.mark.parametrize("mode", ["bench", "check"])
@pytest.mark.parametrize("text", ["", "error: not supported: no Vulkan driver is installed\n", "{}", '{"bench": [1]}'])
def test_other_output_gives_no_metrics(mode, text):
    assert SpacePixel(mode=mode).parse(text) == {}


def test_cpu_speed_is_not_reported_as_a_gpu(tmp_path):
    text = (SAMPLES / "spacepixel_vulkan_hd530.json").read_text()
    (tmp_path / "results.json").write_text(text)
    assert SpacePixel().measured_device(tmp_path).startswith("Intel(R) HD Graphics 530")
    assert SpacePixel().parse_run(tmp_path)
    (tmp_path / "results.json").write_text(text.replace("Intel(R) HD Graphics 530 (SKL GT2)", "llvmpipe (LLVM 23.1.7)"))
    with pytest.raises(RuntimeError, match="measured the CPU"):
        SpacePixel().parse_run(tmp_path)
    assert SpacePixel(device="lavapipe").parse_run(tmp_path)          # asked for by name


# ---------------------------------------------------------------- options
def test_catalogue_entries():
    c = catalogue()
    assert c["spacepixel-d3d12"].os_support == ("windows",)
    assert "linux" in c["spacepixel-opencl"].os_support and "linux" in c["spacepixel-check"].os_support
    assert {c[f"spacepixel-{x}"].suite for x in ("vulkan", "opencl", "d3d11", "d3d12", "check")} == {"spacepixel"}


@pytest.mark.parametrize("bad", [{"api": "opengl"}, {"mode": "play"}])
def test_bad_options(bad):
    with pytest.raises(ValueError):
        SpacePixel("x", **bad)


def test_windows_commands():
    w = FakeWindows(lambda s: CmdResult("ARM64\r\n", "", 0))
    assert SpacePixel()._build(w)[0].endswith("windows-arm64.zip")
    cmd = SpacePixel(api="d3d11", device="o'neill").run_command(w)
    assert "'--api' 'd3d11' '--device' 'o''neill' '--out' 'out'" in cmd and cmd.endswith("exit $rc")
    assert "--headless" in SpacePixel(mode="check").run_command(w)                               # console
    assert "--headless" not in SpacePixel(mode="check").run_command(FakeWindows(display="desktop"))


# ---------------------------------------------------------------- download and lifecycle
def release(path: Path, script: str) -> str:
    with tarfile.open(path, "w:gz") as tf:
        info = tarfile.TarInfo("SpacePixel-0/spacepixel")
        info.size, info.mode = len(script), 0o755
        tf.addfile(info, io.BytesIO(script.encode()))
    return hashlib.sha256(path.read_bytes()).hexdigest()


FAKE = """#!/bin/sh
[ "$1" = --version ] && echo "SpacePixel 0" && exit 0
mkdir -p out/run && cp '%s' out/run/results.json; exit ${FAKE_EXIT:-0}
"""


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(spacepixel, "CACHE", tmp_path / "cache")
    f = tmp_path / "sp.tar.gz"
    sha = release(f, FAKE % (SAMPLES / "spacepixel_vulkan_hd530.json"))
    monkeypatch.setattr(spacepixel, "URL", tmp_path.as_uri() + "/")
    monkeypatch.setattr(spacepixel, "BUILDS", {("linux", "x86_64"): (f.name, sha)})
    w = LocalWorker(Host("loc", "127.0.0.1", os="local", extra={"workdir": str(tmp_path / "w")}))
    real = w.run
    monkeypatch.setattr(w, "run", lambda cmd, **k: CmdResult("x86_64\n", "", 0) if cmd == "uname -m" else real(cmd, **k))
    return w, f, sha


def test_download_checks_and_caches(env):
    _, f, sha = env
    with pytest.raises(RuntimeError, match="wrong checksum"):
        download(f.name, "0" * 64)
    assert not (spacepixel.CACHE / "spacepixel" / f.name).exists()
    p = download(f.name, sha)
    f.unlink()                                              # the second time needs no network
    assert download(f.name, sha) == p


def test_lifecycle(env, monkeypatch):
    w, *_ = env
    b = SpacePixel("sp")
    b.init(w)
    assert not b.is_installed(w)
    b.install(w)
    b.init(w)                                               # unchanged: stays installed
    assert b.is_installed(w) and b.version(w) == "SpacePixel 0"
    run = w.join(b.runs_dir(w), "run1")
    assert w.run_pass(b.run_command(w), run, timeout=30) == 0
    assert len(b.parse_run(Path(run))) == 10
    monkeypatch.setenv("FAKE_EXIT", "1")                    # a failure isn't hidden by the copy after it
    assert w.run_pass(b.run_command(w), run, timeout=30) == 1
    b.uninstall(w)
    assert not b.is_installed(w) and not w.exists(b.src_dir(w))


def test_no_build_for_this_machine():
    w = FakeWindows(lambda s: CmdResult("riscv64", "", 0))
    with pytest.raises(RemoteError, match="no SpacePixel build for windows on riscv64"):
        SpacePixel().init(w)
