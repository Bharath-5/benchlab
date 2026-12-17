"""vkmark - open-source Vulkan benchmark (https://github.com/vkmark/vkmark), Linux.

Built from source like glmark2 (same author, same scene/score output format). Needs a GPU with
a Vulkan driver: e.g. Raspberry Pi 4/5 (v3dv), Intel, AMD, NVIDIA. A Raspberry Pi Zero 2 W or
Pi 3 (VideoCore IV) has no Vulkan driver, so vkmark can't run there.

Status: not yet run on real hardware. The parser follows vkmark's output format; replace the
inline sample in tests/unit/test_vkmark.py with a real log once one exists.
"""
from __future__ import annotations

import shlex

from benchlab.benchmarks import register_suite
from benchlab.benchmarks.base import Benchmark
from benchlab.parsers import RegexParser, Rule
from benchlab.remote import Worker

REPO = "https://github.com/vkmark/vkmark.git"

# vkmark compiles its shaders with glslangValidator at build time.
BUILD_DEPS = {
    "apt-get": ["git", "meson", "ninja-build", "pkg-config", "g++", "libvulkan-dev", "libglm-dev",
                "libassimp-dev", "libxcb1-dev", "libxcb-icccm4-dev", "libdrm-dev", "libgbm-dev",
                "glslang-tools"],
    "pacman": ["git", "meson", "ninja", "pkgconf", "gcc", "vulkan-icd-loader", "vulkan-headers",
               "glm", "assimp", "libxcb", "xcb-util-wm", "libdrm", "mesa", "glslang"],
    "dnf": ["git", "meson", "ninja-build", "pkgconf-pkg-config", "gcc-c++", "vulkan-loader-devel",
            "glm-devel", "assimp-devel", "libxcb-devel", "xcb-util-wm-devel", "libdrm-devel",
            "mesa-libgbm-devel", "glslang"],
    "zypper": ["git", "meson", "ninja", "pkg-config", "gcc-c++", "vulkan-devel", "glm-devel",
               "assimp-devel", "libxcb-devel", "xcb-util-wm-devel", "libdrm-devel",
               "libgbm-devel", "glslang-devel"],
}

PARSER = RegexParser([
    # "                                   vkmark Score: 3887"
    Rule(r"vkmark Score:\s*(?P<score>[\d.]+)", {"vkmark Score": "score"}),
    # "[vertex] device-local=true: FPS: 4352 FrameTime: 0.230 ms"
    Rule(r"^\[(?P<scene>[^\]]+)\]\s*(?P<opts>.*?):\s*FPS:\s*(?P<fps>[\d.]+)",
         {"{scene} {opts} FPS": "fps"}),
])


@register_suite("vkmark")
class Vkmark(Benchmark):
    parser = PARSER
    os_support = ("linux",)

    def __init__(self, name: str = "vkmark", scenes: list[str] | None = None):
        super().__init__(name, scenes=scenes)
        self.scenes = scenes or []          # e.g. ["vertex:device-local=true"]; empty = default set

    def src_dir(self, w: Worker) -> str:
        return w.join(w.workdir, "src", self.suite)

    def _bin(self, w: Worker) -> str:
        return w.join(self.suite_dir(w), "bin", "vkmark")

    def init(self, w: Worker) -> None:
        src = shlex.quote(self.src_dir(w))
        if not w.run("command -v git", check=False).ok:
            w.install_packages({pm: ["git"] for pm in BUILD_DEPS})
        w.make_dir(w.join(w.workdir, "src"))
        w.run(f"if [ -d {src}/.git ]; then git -C {src} pull --ff-only -q; "
              f"else git clone -q --depth 1 {REPO} {src}; fi", timeout=600)

    def install(self, w: Worker) -> None:
        w.install_packages(BUILD_DEPS)
        src, prefix = shlex.quote(self.src_dir(w)), shlex.quote(self.suite_dir(w))
        # Same RAM-scaled job count as glmark2. Wayland is off: x11 (xcb) and drm (kms) only.
        jobs = "$(( $(awk '/MemTotal/{print int($2/1000000)}' /proc/meminfo) )); " \
               "[ $J -lt 1 ] && J=1; [ $J -gt $(nproc) ] && J=$(nproc)"
        w.run(f"J={jobs}; cd {src} && rm -rf build && "
              f"meson setup build -Dwayland=false --prefix={prefix} && "
              f"ninja -j $J -C build install", timeout=4 * 3600)

    def is_installed(self, w: Worker) -> bool:
        return w.exists(self._bin(w))

    def version(self, w: Worker) -> str:
        r = w.run(f"git -C {shlex.quote(self.src_dir(w))} describe --tags --always", check=False)
        return r.stdout.strip() or "unknown"

    def uninstall(self, w: Worker) -> None:
        w.remove(self.suite_dir(w))
        w.remove(self.src_dir(w))
        self.unregister(w)

    def run_command(self, w: Worker) -> str:
        bench = " ".join(f"-b {shlex.quote(s)}" for s in self.scenes)
        exe = shlex.quote(self._bin(w))
        if w.host.display == "drm":
            return f"{exe} --winsys kms {bench}"          # headless: straight to the GPU
        return (f"DISPLAY=:0 XAUTHORITY=${{XAUTHORITY:-$HOME/.Xauthority}} "
                f"{exe} --winsys xcb {bench}")
