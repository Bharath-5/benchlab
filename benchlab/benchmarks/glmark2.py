"""glmark2 - open-source OpenGL benchmark (https://github.com/glmark2/glmark2)."""
from __future__ import annotations

import shlex

from benchlab.benchmarks import register_suite
from benchlab.benchmarks.base import Benchmark
from benchlab.parsers import RegexParser, Rule
from benchlab.remote import Worker

REPO = "https://github.com/glmark2/glmark2.git"

BUILD_DEPS = {
    "apt-get": ["git", "meson", "ninja-build", "pkg-config", "g++", "libpng-dev", "libjpeg-dev",
                "libx11-dev", "libgl-dev", "libegl-dev", "libdrm-dev", "libgbm-dev", "libudev-dev"],
    "pacman": ["git", "meson", "ninja", "pkgconf", "gcc", "libpng", "libjpeg-turbo", "libx11",
               "libglvnd", "libdrm", "mesa", "systemd-libs"],
    "dnf": ["git", "meson", "ninja-build", "pkgconf-pkg-config", "gcc-c++", "libpng-devel",
            "libjpeg-turbo-devel", "libX11-devel", "mesa-libGL-devel", "mesa-libEGL-devel",
            "libdrm-devel", "mesa-libgbm-devel", "systemd-devel"],
    "zypper": ["git", "meson", "ninja", "pkg-config", "gcc-c++", "libpng16-devel",
               "libjpeg8-devel", "libX11-devel", "Mesa-libGL-devel", "Mesa-libEGL-devel",
               "libdrm-devel", "libgbm-devel", "libudev-devel"],
}

PARSER = RegexParser([
    # "                                  glmark2 Score: 254"
    Rule(r"glmark2 Score:\s*(?P<score>[\d.]+)", {"glmark2 Score": "score"}),
    # "[build] use-vbo=false: FPS: 346 FrameTime: 2.895 ms"   ("Unsupported" lines don't match)
    # "[loop] fragment-steps=5:fragment-uniform=true:vertex-steps=5: FPS: 135 ..." - options can
    # contain ':' themselves, so take everything up to the last ": FPS:" (lazy match).
    Rule(r"^\[(?P<scene>[^\]]+)\]\s*(?P<opts>.*?):\s*FPS:\s*(?P<fps>[\d.]+)",
         {"{scene} {opts} FPS": "fps"}),
])


@register_suite("glmark2")
class Glmark2(Benchmark):
    parser = PARSER
    os_support = ("linux",)

    def __init__(self, name: str = "glmark2", scenes: list[str] | None = None):
        super().__init__(name, scenes=scenes)
        self.scenes = scenes or []   # empty = full default run

    # --- Init ----------------------------------------------------------------
    def src_dir(self, w: Worker) -> str:
        return w.join(w.workdir, "src", self.suite)

    def init(self, w: Worker) -> None:
        src = shlex.quote(self.src_dir(w))
        if not w.run("command -v git", check=False).ok:     # fresh/minimal installs
            w.install_packages({pm: ["git"] for pm in BUILD_DEPS})
        w.make_dir(w.join(w.workdir, "src"))
        w.run(f"if [ -d {src}/.git ]; then git -C {src} pull --ff-only -q; "
              f"else git clone -q --depth 1 {REPO} {src}; fi", timeout=600)

        # --- Alternative: copy from a network share instead of git ----------
        # share = "//fileserver/benchmarks"          # SMB/CIFS share
        # mnt = "/mnt/benchshare"
        # creds = "/root/.benchshare.cred"           # contains username=..., password=...
        # w.sudo(f"mkdir -p {mnt} && mount -t cifs {share} {mnt} -o credentials={creds},ro")
        # w.run(f"rm -rf {src} && cp -r {mnt}/glmark2 {src}")
        # w.sudo(f"umount {mnt}")
        #
        # NFS variant:
        # w.sudo(f"mount -t nfs fileserver:/export/benchmarks {mnt} -o ro")

    # --- Setup ---------------------------------------------------------------
    def install(self, w: Worker) -> None:
        w.install_packages(BUILD_DEPS)          # LinuxWorker-only helper (suite is Linux-only)
        src, prefix = shlex.quote(self.src_dir(w)), shlex.quote(self.suite_dir(w))
        # ~1 compiler job per GB of RAM (min 1): a Pi Zero (512 MB) OOMs at -j4.
        jobs = "$(( $(awk '/MemTotal/{print int($2/1000000)}' /proc/meminfo) )); " \
               "[ $J -lt 1 ] && J=1; [ $J -gt $(nproc) ] && J=$(nproc)"
        w.run(f"J={jobs}; cd {src} && rm -rf build && "
              f"meson setup build -Dflavors=x11-gl,drm-gl --prefix={prefix} && "
              f"ninja -j $J -C build install", timeout=4 * 3600)

    def is_installed(self, w: Worker) -> bool:
        return w.exists(self._bin(w, "glmark2")) and w.exists(self._bin(w, "glmark2-drm"))

    def version(self, w: Worker) -> str:
        r = w.run(f"{shlex.quote(self._bin(w, 'glmark2'))} --version", check=False)
        return (r.stdout or r.stderr).strip().splitlines()[0] if r.ok else "unknown"

    def uninstall(self, w: Worker) -> None:
        w.remove(self.suite_dir(w))
        w.remove(self.src_dir(w))
        self.unregister(w)

    # --- Execute -------------------------------------------------------------
    def _bin(self, w: Worker, exe: str) -> str:
        return w.join(self.suite_dir(w), "bin", exe)

    def run_command(self, w: Worker) -> str:
        bench = " ".join(f"-b {shlex.quote(s)}" for s in self.scenes)
        if w.host.display == "drm":
            # Headless: render straight to the GPU via DRM/KMS (user must be in 'video'/'render').
            return f"{shlex.quote(self._bin(w, 'glmark2-drm'))} {bench}"
        # Desktop: needs the benchmark user auto-logged-in on :0.
        return (f"DISPLAY=:0 XAUTHORITY=${{XAUTHORITY:-$HOME/.Xauthority}} "
                f"{shlex.quote(self._bin(w, 'glmark2'))} --fullscreen {bench}")
