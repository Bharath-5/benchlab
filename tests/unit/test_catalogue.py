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


def test_a_local_name_clashing_with_a_builtin_replaces_it_with_a_warning(local):
    # e.g. you defined "vkmark" before benchlab shipped one: everything still loads
    local.write_text("benchmarks:\n- {name: glmark2, suite: glmark2, options: {scenes: [build]}}\n")
    c = benchmarks.catalogue()
    assert c["glmark2"].local and c["glmark2"].scenes == ["build"]
    assert "glmark2-shading" in c
    assert any("replaces the built-in" in p for p in benchmarks.PROBLEMS)


@pytest.mark.parametrize("text", [
    "benchmarks:\n\t- {name: x}\n",                     # not YAML (tab)
    "- {name: x, suite: selftest}\n",                    # a list, not a mapping
    "benchmarks: {name: x}\n",                           # benchmarks: is not a list
])
def test_a_broken_local_file_does_not_stop_the_builtins(local, text):
    local.write_text(text)
    c = benchmarks.catalogue()
    assert "glmark2" in c and not any(b.local for b in c.values())
    assert benchmarks.PROBLEMS
    with pytest.raises(ValueError):                       # the form reports it instead of a 500
        benchmarks.save_local(ENTRY)


def test_bad_local_entries_are_skipped_not_fatal(local):
    local.write_text("benchmarks:\n- {name: x, suite: nope}\n- {name: ok, suite: selftest}\n"
                     "- {name: ok, suite: selftest}\n")
    c = benchmarks.catalogue()
    assert c["ok"].local and "x" not in c
    assert len(benchmarks.PROBLEMS) == 2


@pytest.mark.parametrize("name", ["../..", "a/b", "..", ".hidden", "a b", "C:\\x", "x" * 65, ""])
def test_benchmark_names_must_be_safe_folder_names(local, name):
    # runs_dir is <workdir>/runs/<name> and cleanup deletes it: "../.." would delete $HOME
    with pytest.raises(ValueError):
        benchmarks.save_local({**ENTRY, "name": name, "options": {**ENTRY["options"], "package": "foo"}})
    assert not local.exists()
