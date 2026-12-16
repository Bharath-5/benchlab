import shutil
from pathlib import Path

from benchlab.reparse import reparse_session
from benchlab.results import build_rows, write_csv, write_summary

SAMPLES = Path(__file__).parent / "samples"


def test_csv_columns_and_average_with_missing_value(tmp_path):
    runs = [{"Score": 100, "A": 1.0}, {"Score": 110, "A": 2.0}, {"Score": 120}]
    rows = build_rows(runs)
    assert rows[0] == ["Score", 100, 110, 120, 110.0]
    assert rows[1] == ["A", 1.0, 2.0, "", 1.5]        # missing value: blank, avg of the rest
    path = write_csv(tmp_path / "h_b.csv", runs)
    assert path.read_text().splitlines()[0] == "Metric,Run1,Run2,Run3,Avg"


def test_summary_pivots_hosts_into_columns(tmp_path):
    write_csv(tmp_path / "a" / "a_bench.csv", [{"Score": 10}, {"Score": 20}])
    write_csv(tmp_path / "b" / "b_bench.csv", [{"Score": 30}])
    out = write_summary(tmp_path)
    assert out.read_text().splitlines() == ["Benchmark,Metric,a,b", "bench,Score,15.0,30.0"]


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
