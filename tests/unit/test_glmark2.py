"""glmark2 parser against a synthetic log and a real one (Raspberry Pi Zero 2 W, glmark2-drm)."""
from pathlib import Path

from benchlab.benchmarks.glmark2 import Glmark2

SAMPLES = Path(__file__).parent / "samples"


def test_parse_synthetic_log():
    m = Glmark2().parse((SAMPLES / "glmark2_run1.log").read_text())
    assert m["glmark2 Score"] == 6811
    assert m["build use-vbo=false FPS"] == 7183
    assert m["terrain <default> FPS"] == 1302
    assert not any("jellyfish" in k for k in m)       # "Unsupported" scenes are dropped
    assert list(m)[0] == "glmark2 Score"


def test_parse_real_log_keeps_scenes_whose_options_contain_colons():
    text = (SAMPLES / "glmark2_rpi_zero2w.log").read_text()
    m = Glmark2().parse(text)
    assert len(m) == text.count("FPS:") + 1 == 34    # every scene + the score
    assert m["glmark2 Score"] == 254
    assert m["loop fragment-steps=5:fragment-uniform=true:vertex-steps=5 FPS"] == 135


def test_parse_error_output():
    assert Glmark2().parse("Error: main: Could not initialize canvas\n") == {}
