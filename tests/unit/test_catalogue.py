import pytest

from benchlab import benchmarks


def test_catalogue_builds_variants_with_options():
    c = benchmarks.catalogue()
    assert c["glmark2-shading"].suite == "glmark2"
    assert c["glmark2-shading"].scenes == ["shading"]
    assert c["glmark2"].scenes == []


def test_catalogue_rejects_unknown_suite_and_duplicates(tmp_path):
    f = tmp_path / "c.yaml"
    f.write_text("benchmarks:\n- {name: x, suite: nope}\n")
    with pytest.raises(ValueError, match="unknown suite"):
        benchmarks.load_catalogue(f)
    f.write_text("benchmarks:\n- {name: x, suite: selftest}\n- {name: x, suite: selftest}\n")
    with pytest.raises(ValueError, match="duplicate"):
        benchmarks.load_catalogue(f)
