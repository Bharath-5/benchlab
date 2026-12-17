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


@pytest.fixture
def local(tmp_path, monkeypatch):
    f = tmp_path / "benchmarks.yaml"
    monkeypatch.setattr(benchmarks, "LOCAL_CATALOGUE", f)
    benchmarks.reload()
    yield f
    benchmarks.reload()


ENTRY = {"name": "mine", "suite": "custom", "options": {
    "source": "examples/hello-bench", "linux": {"run": "true"},
    "parser": {"regex": [{"pattern": "S: (?P<v>\\d+)", "metrics": {"S": "v"}}]}}}


def test_local_catalogue_is_merged_and_marked(local):
    benchmarks.save_local(ENTRY)
    assert local.read_text().startswith("# Your own benchmarks")
    c = benchmarks.catalogue()
    assert c["mine"].local and not c["glmark2"].local
    assert benchmarks.local_entries() == [ENTRY]


def test_local_catalogue_refuses_bad_or_taken_names(local):
    with pytest.raises(ValueError, match="already exists"):
        benchmarks.save_local({**ENTRY, "name": "glmark2"})
    with pytest.raises(ValueError, match="give commands"):
        benchmarks.save_local({**ENTRY, "options": {**ENTRY["options"], "linux": {}}})
    with pytest.raises(ValueError, match="unexpected keyword"):
        benchmarks.save_local({**ENTRY, "options": {**ENTRY["options"], "colour": "red"}})
    assert not local.exists()                                # nothing written


def test_local_catalogue_edit_and_delete(local):
    benchmarks.save_local(ENTRY)
    benchmarks.save_local({**ENTRY, "name": "mine2"}, replace="mine")     # rename
    assert [e["name"] for e in benchmarks.local_entries()] == ["mine2"]
    with pytest.raises(ValueError, match="not one of your"):
        benchmarks.save_local(ENTRY, replace="glmark2")
    assert benchmarks.delete_local("mine2") and not benchmarks.delete_local("mine2")
    assert "mine2" not in benchmarks.catalogue()


def test_a_local_name_clashing_with_the_builtin_catalogue_is_an_error(local):
    local.write_text("benchmarks:\n- {name: glmark2, suite: glmark2}\n")
    with pytest.raises(ValueError, match="duplicate"):
        benchmarks.catalogue()
