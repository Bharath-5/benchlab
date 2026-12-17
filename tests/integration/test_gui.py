"""The GUI server end to end: its API, a parallel run with per-host plans, Stop, and the
local-only guards. Runs the real server in a subprocess against fake `os: local` hosts."""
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
    env = {**os.environ, "BENCHLAB_INVENTORY": str(inv), "BENCHLAB_RESULTS": str(tmp_path / "results")}
    p = subprocess.Popen([sys.executable, "-m", "benchlab.gui.server", "--port", "0", "--no-browser"],
                         env=env, stdout=subprocess.PIPE, text=True)
    url = re.search(r"http://\S+/", p.stdout.readline()).group(0)
    yield url, tmp_path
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
