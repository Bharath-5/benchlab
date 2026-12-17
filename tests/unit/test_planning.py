import pytest

from benchlab import benchmarks, planning
from benchlab.inventory import Host

HOSTS = [Host("a", "10.0.0.1"), Host("b", "10.0.0.2")]


def test_select_hosts():
    assert planning.select_hosts("all", HOSTS) == HOSTS
    assert planning.select_hosts("b, a", HOSTS) == [HOSTS[1], HOSTS[0]]
    with pytest.raises(ValueError, match="nope"):
        planning.select_hosts("a,nope", HOSTS)


def test_plan_suite_order_groups_suites_stably():
    c = benchmarks.catalogue()
    given = [c["glmark2"], c["selftest-a"], c["glmark2-shading"], c["selftest-b"]]
    assert [b.name for b in planning.plan(given, "suite")] == [
        "glmark2", "glmark2-shading", "selftest-a", "selftest-b"]
    assert planning.plan(given, "given") == given
    with pytest.raises(ValueError):
        planning.plan(given, "random")


def test_build_cases_and_lookahead():
    c = benchmarks.catalogue()
    plan_ = [c["glmark2"], c["glmark2-shading"]]
    cases = planning.build_cases(planning.same_plan(HOSTS, plan_))
    assert [x.id for x in cases] == ["a-glmark2", "a-glmark2-shading", "b-glmark2", "b-glmark2-shading"]
    assert [x.next_bench and x.next_bench.name for x in cases] == ["glmark2-shading", None] * 2
    assert planning.next_in_plan(plan_, 0).name == "glmark2-shading"
    assert planning.next_in_plan(plan_, 1) is None


def test_should_uninstall():
    c = benchmarks.catalogue()
    assert planning.should_uninstall(c["glmark2"], c["glmark2-shading"]) is False  # same suite
    assert planning.should_uninstall(c["glmark2"], None) is True                   # last one
    assert planning.should_uninstall(c["glmark2"], c["selftest-a"]) is True        # other suite


def test_plan_file_gives_each_host_its_own_list(tmp_path):
    f = tmp_path / "plan.yaml"
    f.write_text("hosts:\n  b: [selftest-a, glmark2, selftest-b]\n  a: [glmark2]\n  c: []\n")
    inv = [*HOSTS, Host("c", "10.0.0.3")]
    plans = planning.load_plan_file(f, inv, benchmarks.get, order="suite")
    assert [(h.hostname, [b.name for b in p]) for h, p in plans] == [
        ("b", ["selftest-a", "selftest-b", "glmark2"]), ("a", ["glmark2"])]
    cases = planning.build_cases(plans)
    assert [(c.id, c.host_index, c.position) for c in cases][-1] == ("a-glmark2", 1, 0)
    assert cases[0].next_bench.name == "selftest-b" and cases[2].next_bench is None


def test_plan_file_rejects_unknown_names(tmp_path):
    f = tmp_path / "plan.yaml"
    f.write_text("hosts:\n  nope: [glmark2]\n")
    with pytest.raises(ValueError, match="nope"):
        planning.load_plan_file(f, HOSTS, benchmarks.get)
    f.write_text("hosts:\n  a: [glmark2, glmark2]\n")
    with pytest.raises(ValueError, match="more than once"):
        planning.load_plan_file(f, HOSTS, benchmarks.get)
    f.write_text("hosts:\n  a: [nope]\n")
    with pytest.raises(KeyError, match="nope"):
        planning.load_plan_file(f, HOSTS, benchmarks.get)
