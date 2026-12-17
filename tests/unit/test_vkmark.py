from benchlab.benchmarks import catalogue
from benchlab.benchmarks.vkmark import Vkmark
from benchlab.inventory import Host

# Format of vkmark's output (same as glmark2's). Not from a real device yet: replace with
# tests/unit/samples/vkmark_<device>.log once vkmark has run on real hardware.
OUTPUT = """\
=======================================================
    vkmark 2025.01
=======================================================
    Vendor ID:      0x8086
    Device Name:    Intel(R) HD Graphics 530 (SKL GT2)
=======================================================
[vertex] device-local=true: FPS: 4352 FrameTime: 0.230 ms
[texture] anisotropy=0: FPS: 3814 FrameTime: 0.262 ms
[shading] shading=phong: FPS: 3507 FrameTime: 0.285 ms
[effect2d] kernel=edge: FPS: Unsupported
=======================================================
                                   vkmark Score: 3887
=======================================================
"""


def test_parse():
    m = Vkmark().parse(OUTPUT)
    assert m["vkmark Score"] == 3887
    assert m["vertex device-local=true FPS"] == 4352
    assert m["shading shading=phong FPS"] == 3507
    assert len(m) == 4                                   # "Unsupported" lines are skipped


def test_run_command_picks_the_window_system():
    class W:
        workdir = "/home/b/benchlab"
        join = staticmethod(lambda *p: "/".join(p))
        def __init__(self, display):
            self.host = Host("h", "1", os="linux", display=display)
    b = Vkmark("vk", scenes=["vertex"])
    assert b.run_command(W("drm")) == "/home/b/benchlab/suites/vkmark/bin/vkmark --winsys kms -b vertex"
    assert "DISPLAY=:0" in b.run_command(W("x11")) and "--winsys xcb" in b.run_command(W("x11"))


def test_catalogue_entries():
    assert catalogue()["vkmark"].suite == "vkmark"
