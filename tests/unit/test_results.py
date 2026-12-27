import shutil
from pathlib import Path

from benchlab.reparse import reparse_session
import json

from benchlab.results import build_rows, noisy_metrics, pending_cases, stats, write_csv, write_session, write_summary

SAMPLES = Path(__file__).parent / "samples"


def test_csv_columns_and_average_with_missing_value(tmp_path):
    runs = [{"Score": 100, "A": 1.0}, {"Score": 110, "A": 2.0}, {"Score": 120}]
    rows = build_rows(runs)
    #                 runs           Avg    Min  Max  StdDev CV%
    assert rows[0] == ["Score", 100, 110, 120, 110.0, 100, 120, 10.0, 9.09]
    assert rows[1] == ["A", 1.0, 2.0, "", 1.5, 1.0, 2.0, 0.707, 47.14]   # missing: blank, stats of the rest
    path = write_csv(tmp_path / "h_b.csv", runs)
    assert path.read_text().splitlines()[0] == "Metric,Run1,Run2,Run3,Avg,Min,Max,StdDev,CV%"
    assert noisy_metrics(path) == [("Score", 9.09), ("A", 47.14)]
    assert noisy_metrics(path, limit=10) == [("A", 47.14)]


def test_stats_edge_cases():
    assert stats([]) == {"Avg": None, "Min": None, "Max": None, "StdDev": None, "CV%": None}
    assert stats([5.0]) == {"Avg": 5.0, "Min": 5.0, "Max": 5.0, "StdDev": None, "CV%": None}
    assert stats([0.0, 0.0])["CV%"] is None                       # no division by a zero mean
    assert stats([60.0, 60.0, 60.0])["CV%"] == 0.0


def test_summary_pivots_hosts_into_columns(tmp_path):
    write_csv(tmp_path / "a" / "a_bench.csv", [{"Score": 10}, {"Score": 20}])
    write_csv(tmp_path / "b" / "b_bench.csv", [{"Score": 30}])
    out = write_summary(tmp_path)
    assert out.read_text().splitlines() == ["Benchmark,Metric,a,b", "bench,Score,15.0,30.0"]
    (tmp_path / "a" / "device.json").write_text(json.dumps({"GPU": "vc4", "OS": "Debian 12"}))
    lines = write_summary(tmp_path).read_text().splitlines()
    assert lines[1:3] == ["device,OS,Debian 12,", "device,GPU,vc4,"]   # facts first, in a fixed order
    (tmp_path / "b" / "bench").mkdir()
    (tmp_path / "b" / "bench" / "gpu.txt").write_text("RTX 3050 [621.47]\n")
    lines = write_summary(tmp_path).read_text().splitlines()
    assert lines[3:] == ["device,GPU used by bench,,RTX 3050 [621.47]", "bench,Score,15.0,30.0"]


def test_pending_cases_lists_planned_benchmarks_without_a_csv(tmp_path):
    write_session(tmp_path, plan={"a": ["x", "y"], "b": ["x"]}, runs=1)
    write_csv(tmp_path / "a" / "a_x.csv", [{"S": 1}])
    assert pending_cases(tmp_path) == {"a": ["y"], "b": ["x"]}
    write_session(tmp_path, status="complete")                     # update keeps the plan
    assert pending_cases(tmp_path) == {"a": ["y"], "b": ["x"]}


def test_reparse_current_and_legacy_layouts(tmp_path):
    log = SAMPLES / "glmark2_rpi_zero2w.log"
    for i in (1, 2):                                   # current: <host>/<bench>/run_logs/runN/
        d = tmp_path / "new" / "glmark2" / "run_logs" / f"run{i}"
        d.mkdir(parents=True)
        shutil.copy(log, d / "stdout.log")
    legacy = tmp_path / "old" / "run_logs" / "glmark2"  # first release: <host>/run_logs/<bench>/
    legacy.mkdir(parents=True)
    shutil.copy(log, legacy / "run1.log")
    (tmp_path / "old" / "old_glmark2.csv").write_text("stale")

    written = reparse_session(tmp_path)
    assert sorted(p.name for p in written) == ["new_glmark2.csv", "old_glmark2.csv"]
    assert len((tmp_path / "new" / "new_glmark2.csv").read_text().splitlines()) == 35   # header+34
    assert (tmp_path / "old" / "old_glmark2.csv.bak").read_text() == "stale"
    assert (tmp_path / "summary.csv").exists()
