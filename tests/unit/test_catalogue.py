import pytest

from benchlab import benchmarks
from benchlab.results import write_csv, write_summary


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


def test_plan_suite_order_groups_suites_stably():
    c = benchmarks.catalogue()
    given = [c["glmark2"], c["selftest-a"], c["glmark2-shading"], c["selftest-b"]]
    assert [b.name for b in benchmarks.plan(given, "suite")] == [
        "glmark2", "glmark2-shading", "selftest-a", "selftest-b"]
    assert benchmarks.plan(given, "given") == given


def test_summary_pivots_hosts_into_columns(tmp_path):
    write_csv(tmp_path / "a" / "a_bench.csv", [{"Score": 10}, {"Score": 20}])
    write_csv(tmp_path / "b" / "b_bench.csv", [{"Score": 30}])
    out = write_summary(tmp_path)
    assert out.read_text().splitlines() == ["Benchmark,Metric,a,b", "bench,Score,15.0,30.0"]
