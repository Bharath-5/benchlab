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
    cases = planning.build_cases(HOSTS, plan_)
    assert [x.id for x in cases] == ["a-glmark2", "a-glmark2-shading", "b-glmark2", "b-glmark2-shading"]
    assert planning.next_in_plan(plan_, 0).name == "glmark2-shading"
    assert planning.next_in_plan(plan_, 1) is None


def test_should_uninstall():
    c = benchmarks.catalogue()
    assert planning.should_uninstall(c["glmark2"], c["glmark2-shading"]) is False  # same suite
    assert planning.should_uninstall(c["glmark2"], None) is True                   # last one
    assert planning.should_uninstall(c["glmark2"], c["selftest-a"]) is True        # other suite
