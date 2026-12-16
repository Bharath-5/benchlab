from pathlib import Path

import pytest

from benchlab import benchmarks
from benchlab.benchmarks.glmark2 import Glmark2
from benchlab.results import build_rows, write_csv

SAMPLES = Path(__file__).parent / "samples"


def test_glmark2_parse():
    m = Glmark2().parse((SAMPLES / "glmark2_run1.log").read_text())
    assert m["glmark2 Score"] == 6811
    assert m["build use-vbo=false FPS"] == 7183
    assert m["shading shading=phong FPS"] == 8420
    assert m["terrain <default> FPS"] == 1302
    assert not any("jellyfish" in k for k in m)       # unsupported scenes are dropped
    assert list(m)[0] == "glmark2 Score"


def test_glmark2_parse_empty():
    assert Glmark2().parse("Error: main: Could not initialize canvas\n") == {}


def test_csv_avg_and_columns(tmp_path):
    runs = [{"Score": 100, "A": 1.0}, {"Score": 110, "A": 2.0}, {"Score": 120}]
    rows = build_rows(runs)
    assert rows[0] == ["Score", 100, 110, 120, 110.0]
    assert rows[1] == ["A", 1.0, 2.0, "", 1.5]       # missing value: blank, avg of the rest
    path = write_csv(tmp_path / "h_b.csv", runs)
    assert path.read_text().splitlines()[0] == "Metric,Run1,Run2,Run3,Avg"


@pytest.mark.parametrize("cur,nxt,expected", [
    ("glmark2", "glmark2-shading", False),   # same suite -> keep installed
    ("glmark2", None, True),                 # last test on host -> uninstall
])
def test_should_uninstall(cur, nxt, expected):
    nb = benchmarks.get(nxt) if nxt else None
    assert benchmarks.should_uninstall(benchmarks.get(cur), nb) is expected


def test_should_uninstall_other_suite():
    class Other(Glmark2):
        suite = "3dmark"
    assert benchmarks.should_uninstall(Glmark2(), Other("firestrike")) is True
