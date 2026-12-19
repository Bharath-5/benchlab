"""The GUI server end to end: its API, a parallel run with per-host plans, Stop, and the
local-only guards. Runs the real server in a subprocess against fake `os: local` hosts."""
import http.cookiejar
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request

import pytest
import yaml

HOSTS = [f"dev{i}" for i in range(1, 5)]


@pytest.fixture
def gui(tmp_path):
    inv = tmp_path / "hosts.yaml"
    inv.write_text(yaml.safe_dump({"hosts": [
        {"hostname": h, "ip": "127.0.0.1", "os": "local", "extra": {"workdir": str(tmp_path / h)}}
        for h in HOSTS]}))
    env = {**os.environ, "BENCHLAB_INVENTORY": str(inv), "BENCHLAB_RESULTS": str(tmp_path / "results"),
           "BENCHLAB_LOCAL_CATALOGUE": str(tmp_path / "benchmarks.yaml")}
    p = subprocess.Popen([sys.executable, "-m", "benchlab.gui.server", "--port", "0", "--no-browser"],
                         env=env, stdout=subprocess.PIPE, text=True)
    sign_in = re.search(r"http://\S+", p.stdout.readline()).group(0)
    # Every urlopen in these tests goes through a cookie jar that has signed in.
    urllib.request.install_opener(urllib.request.build_opener(
        urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar())))
    with urllib.request.urlopen(sign_in) as r:                 # sets the cookie, redirects to /
        assert r.url.endswith("/") and "token" not in r.url
    url = sign_in.split("?")[0]
    yield url, tmp_path
    urllib.request.install_opener(None)
    p.terminate()
    p.wait(10)


def call(url, path, body=None, headers=None):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(url + path.lstrip("/"), data=data, headers={
        **({"Content-Type": "application/json"} if body is not None else {}), **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def wait_done(url, timeout=120):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        _, st = call(url, "/api/job")
        if not st["running"]:
            return st
        time.sleep(0.3)
    raise AssertionError("run did not finish")


def test_page_and_state(gui):
    url, _ = gui
    with urllib.request.urlopen(url) as r:
        assert b"<title>benchlab</title>" in r.read()
    _, st = call(url, "/api/state")
    assert [h["hostname"] for h in st["hosts"]] == HOSTS
    assert {"selftest-a", "glmark2", "winsat"} <= {b["name"] for b in st["benchmarks"]}
    assert call(url, "/api/hosts/status")[1] == {h: True for h in HOSTS}
    assert call(url, "/static/../server.py")[0] == 404


def test_rejects_foreign_host_origin_and_non_json(gui):
    url, _ = gui
    assert call(url, "/api/state", headers={"Host": "evil.example:80"})[0] == 403
    assert call(url, "/api/stop", {}, headers={"Origin": "http://evil.example"})[0] == 403
    req = urllib.request.Request(url + "api/stop", data=b"{}", headers={"Content-Type": "text/plain"})
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(req)
    assert e.value.code == 415


def test_needs_the_sign_in_key(gui):
    url, _ = gui
    anon = urllib.request.build_opener()                       # no cookie
    for path, body in (("api/state", None), ("api/stop", b"{}"), ("", None)):
        req = urllib.request.Request(url + path, data=body, headers={"Content-Type": "application/json"})
        with pytest.raises(urllib.error.HTTPError) as e:
            anon.open(req)
        assert e.value.code == 403
    with pytest.raises(urllib.error.HTTPError) as e:
        anon.open(url + "?token=wrong")
    assert e.value.code == 403 and b"printed in its terminal" in e.value.read()
    # another page on localhost (other port) is refused even though the cookie would go along
    port = url.rsplit(":", 1)[1].strip("/")
    assert call(url, "/api/stop", {}, headers={"Origin": f"http://127.0.0.1:{int(port) + 1}"})[0] == 403
    assert call(url, "/api/stop", {}, headers={"Origin": f"http://127.0.0.1:{port}"})[0] == 200


def test_validates_the_plan(gui):
    url, _ = gui
    assert "glmark2 does not run on local" in call(url, "/api/run", {"plan": {"dev1": ["glmark2"]}})[1]["error"]
    assert "not in the inventory" in call(url, "/api/run", {"plan": {"nope": ["selftest-a"]}})[1]["error"]
    assert "nothing to run" in call(url, "/api/run", {"plan": {"dev1": []}})[1]["error"]
    assert "runs must be" in call(url, "/api/run", {"plan": {"dev1": ["selftest-a"]}, "runs": 0})[1]["error"]


def test_parallel_run_with_a_plan_per_host(gui):
    url, _ = gui
    plan = {"dev1": ["selftest-a"], "dev2": ["selftest-b", "selftest-a"],
            "dev3": ["selftest-fail"], "dev4": ["selftest-b"]}
    assert call(url, "/api/run", {"plan": plan, "runs": 2, "cooldown": 0, "skip_reboot": True}) == (200, {"started": True})
    assert call(url, "/api/run", {"plan": plan})[0] == 409          # one run at a time
    st = wait_done(url)
    assert st["exitcode"] == 1                                       # dev3's benchmark crashes
    kinds = [e["kind"] for e in st["events"]]
    assert kinds[0] == "session" and kinds[-1] == "done"
    pids = {e["host"]: e["pid"] for e in st["events"] if e.get("host")}
    assert len(set(pids.values())) == 4                              # one process per host
    hdr, *rows = st["summary"]
    assert hdr == ["Benchmark", "Metric", "dev1", "dev2", "dev4"]
    assert ["selftest-a", "Score", "101.5", "101.5", ""] in rows
    # a later poll only returns what is new
    later = call(url, f"/api/job?since={st['next']}")[1]
    assert later["events"] == []
    # ...but still the summary: the GUI's last poll may come after the "done" event
    assert later["summary"] == st["summary"]


def test_stop_ends_every_process(gui):
    url, _ = gui
    plan = {h: ["selftest-slow"] for h in HOSTS}
    call(url, "/api/run", {"plan": plan, "runs": 5, "cooldown": 0, "skip_reboot": True})
    time.sleep(3)
    call(url, "/api/stop", {})
    st = wait_done(url, timeout=30)
    assert st["stopped"] and st["exitcode"] != 0
    pids = {e["pid"] for e in st["events"]}
    time.sleep(0.5)
    alive = [p for p in pids if os.path.exists(f"/proc/{p}")] if sys.platform == "linux" else []
    assert alive == [], f"processes survived Stop: {alive}"


def test_history_compare_data_download_and_resume(gui):
    url, tmp = gui
    plan = {"dev1": ["selftest-a"], "dev2": ["selftest-b", "selftest-a"]}
    call(url, "/api/run", {"plan": plan, "runs": 2, "cooldown": 0, "skip_reboot": True})
    wait_done(url)
    _, hist = call(url, "/api/sessions")
    [s] = hist["sessions"]
    assert s["status"] == "complete" and s["results"] == 3 == s["planned"] and not s["resumable"]
    _, d = call(url, f"/api/session?name={s['name']}")
    assert d["stats"]["selftest-a"]["Score"]["dev1"]["CV%"] == "0.7"
    assert d["stats"]["selftest-a"]["Score"]["dev1"]["runs"] == ["101.0", "102.0"]
    assert set(d["devices"]) == {"dev1", "dev2"} and d["devices"]["dev1"].get("Kernel")
    assert "summary.csv" in d["files"] and "dev2/dev2_selftest-b.csv" in d["files"]

    with urllib.request.urlopen(f"{url}api/download?session={s['name']}&file=summary.csv") as r:
        assert r.headers["Content-Disposition"] == 'attachment; filename="summary.csv"'
        assert r.read().startswith(b"Benchmark,Metric,dev1,dev2")
    for bad in ("../hosts.yaml", "dev1/sysinfo.txt", "/etc/passwd"):
        assert call(url, f"/api/download?session={s['name']}&file={bad}")[0] == 404
    assert call(url, "/api/session?name=..")[0] == 404

    # A power cut: the session never finished and one result is missing -> resume it.
    sess = tmp / "results" / s["name"]
    meta = yaml.safe_load((sess / "session.yaml").read_text())
    (sess / "session.yaml").write_text(yaml.safe_dump({**meta, "status": "running"}))
    (sess / "dev2" / "dev2_selftest-a.csv").unlink()
    _, hist = call(url, "/api/sessions")
    assert hist["sessions"][0]["status"] == "interrupted" and hist["sessions"][0]["resumable"]
    status, r = call(url, "/api/resume", {"session": s["name"]})
    assert status == 200 and r["pending"] == {"dev2": ["selftest-a"]}
    st = wait_done(url)
    assert st["exitcode"] == 0
    assert any(e.get("message", "").startswith("resume: ") for e in st["events"])
    assert yaml.safe_load((sess / "session.yaml").read_text())["status"] == "complete"
    assert "nothing to resume" in call(url, "/api/resume", {"session": s["name"]})[1]["error"]


def test_your_own_benchmark_form_endpoints(gui):
    url, tmp = gui
    entry = {"name": "mine", "suite": "custom", "options": {
        "source": "examples/hello-bench", "linux": {"install": "sh install.sh", "run": '"$BENCH_PREFIX/bench.sh" 2000'},
        "parser": {"regex": [{"pattern": r"^Score:\s*(?P<v>\d+)", "metrics": {"Score": "v"}}]}}}
    assert call(url, "/api/benchmarks/source", {"path": "examples/hello-bench"})[1]["files"] == 5
    assert call(url, "/api/benchmarks/source", {"path": "/no/such/dir"})[1]["exists"] is False
    assert call(url, "/api/benchmarks/test", {"parser": entry["options"]["parser"], "sample": "Score: 7\n"})[1] == {"metrics": {"Score": 7.0}}
    assert "parser" in call(url, "/api/benchmarks/test", {"parser": {"regex": [{"pattern": "(", "metrics": {"a": "b"}}]}})[1]["error"]
    assert call(url, "/api/benchmarks", {"entry": entry})[0] == 200
    assert "already exists" in call(url, "/api/benchmarks", {"entry": entry})[1]["error"]
    _, st = call(url, "/api/state")
    assert {"name": "mine", "local": True} .items() <= next(b for b in st["benchmarks"] if b["name"] == "mine").items()
    assert (tmp / "benchmarks.yaml").exists()

    call(url, "/api/run", {"plan": {"dev1": ["mine"]}, "runs": 1, "cooldown": 0, "skip_reboot": True})
    st = wait_done(url)
    assert st["exitcode"] == 0 and st["summary"][-1][:2] == ["mine", "Score"]

    assert call(url, "/api/benchmarks/delete", {"name": "mine"})[0] == 200
    assert call(url, "/api/benchmarks/delete", {"name": "glmark2"})[0] == 404
