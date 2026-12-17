"""benchlab GUI: a local web page for discover -> schedule -> run, on top of the same engine.

    benchlab-gui [--port 8765] [--no-browser]

The page talks to this small server (standard library only). Nothing here duplicates the
engine: scanning and onboarding call benchlab.discover / benchlab.remote.onboarding, and a run
is the same pytest command as the text mode, with one benchmark list per host (--plan) and
one process per host (-n). Progress comes back through benchlab/events.py.

The server listens on 127.0.0.1 only, and refuses requests whose Host or Origin header is not
this server (DNS rebinding, cross-site POSTs). Passwords typed into the page are used for
onboarding and never stored, exactly as in `benchlab-discover`.
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import threading
import time
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import yaml

from benchlab import benchmarks, events, inventory, planning, results
from benchlab.inventory import PROJECT_ROOT, Host
from benchlab.net import port_open

STATIC = Path(__file__).with_name("static")
STEPS_FILE = PROJECT_ROOT / "tests" / "test_benchmarks.py"
CONTENT_TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
                 ".css": "text/css; charset=utf-8", ".svg": "image/svg+xml"}
LOCAL_NAMES = {"127.0.0.1", "localhost", "[::1]"}


SESSION_NAME = re.compile(r"^\w[\w.-]*$")      # a folder name: no "..", no "/"


class Download:
    """A handler result sent as a file instead of JSON."""

    def __init__(self, path: Path, ctype: str = "text/csv; charset=utf-8"):
        self.path, self.ctype = path, ctype


class ApiError(Exception):
    def __init__(self, message: str, status: HTTPStatus = HTTPStatus.BAD_REQUEST):
        super().__init__(message)
        self.status = status


# ============================================================ runs
class Job:
    """One pytest run started from the page: plan file, events file and output in a temp dir."""

    def __init__(self, plan: dict[str, list[str]], *, runs: int, cooldown: float = 60,
                 order: str = "given", skip_reboot: bool = False, resume: Path | None = None):
        self.dir = Path(tempfile.mkdtemp(prefix="benchlab-gui-"))
        self.plan, self.runs = plan, runs
        self.events_file = self.dir / "events.jsonl"
        self.output_file = self.dir / "pytest.log"
        self.cmd = [sys.executable, "-m", "pytest", str(STEPS_FILE), "-p", "no:cacheprovider",
                    "-v", "-n", str(len(plan))]
        if resume:                       # the session's own plan and settings
            self.cmd += ["--resume", str(resume)]
        else:
            plan_file = self.dir / "plan.yaml"
            plan_file.write_text(yaml.safe_dump({"hosts": plan}, sort_keys=False))
            self.cmd += ["--plan", str(plan_file), "--runs", str(runs),
                         "--cooldown", f"{cooldown:g}", "--order", order]
            if skip_reboot:
                self.cmd.append("--skip-reboot")
        env = {**os.environ, events.EVENTS_ENV: str(self.events_file)}
        # Own process group, so Stop also ends the per-host pytest-xdist processes.
        group = ({"start_new_session": True} if os.name == "posix"
                 else {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP})
        self.started = time.time()
        self.stopped = False
        with open(self.output_file, "wb") as out:
            self.proc = subprocess.Popen(self.cmd, cwd=PROJECT_ROOT, env=env, stdout=out,
                                         stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, **group)

    @property
    def running(self) -> bool:
        return self.proc.poll() is None

    def session_dir(self) -> str | None:
        """The results folder of this run (from its first event), once known."""
        evs, _ = events.read(self.events_file)
        return next((str(e["results"]) for e in evs if e["kind"] == "session"), None)

    def stop(self) -> None:
        if not self.running:
            return
        self.stopped = True
        if os.name == "posix":
            os.killpg(self.proc.pid, signal.SIGTERM)
        else:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(self.proc.pid)],
                           capture_output=True, check=False)

    def status(self, since: int = 0) -> dict:
        running = self.running                   # before reading, so no event is missed
        evs, offset = events.read(self.events_file, since)
        out = {"running": running, "events": evs, "next": offset, "plan": self.plan,
               "runs": self.runs, "started": self.started, "stopped": self.stopped,
               "command": " ".join(self.cmd)}
        if not running:
            out["exitcode"] = self.proc.returncode
            out["output_tail"] = self.output_file.read_bytes()[-6000:].decode(errors="replace")
        return out


def read_summary(path: str | None) -> list[list[str]]:
    if not path or not Path(path).is_file():
        return []
    with open(path, newline="") as f:
        return list(csv.reader(f))


# ============================================================ API
class App:
    """State shared by all requests: the current job and a scan lock."""

    def __init__(self):
        self.job: Job | None = None
        self.lock = threading.Lock()
        self.scan_lock = threading.Lock()

    # --- reads
    def state(self) -> dict:
        from benchlab.discover import default_subnet
        try:
            subnet = default_subnet()
        except OSError:
            subnet = "192.168.1.0/24"
        return {
            "hosts": [asdict(h) for h in inventory.load()],
            "benchmarks": [{"name": b.name, "suite": b.suite, "os": list(b.os_support),
                            "options": b.options, "local": b.local}
                           for b in benchmarks.catalogue().values()],
            "local_entries": benchmarks.local_entries(),
            "local_catalogue": str(benchmarks.LOCAL_CATALOGUE),
            "subnet": subnet,
            "results_root": str(_results_root()),
            "job": self.job is not None,
        }

    def host_status(self) -> dict[str, bool]:
        hosts = inventory.load()
        with ThreadPoolExecutor(max_workers=max(1, min(32, len(hosts)))) as pool:
            up = pool.map(lambda h: h.os == "local" or port_open(h.address, h.port, timeout=1.5), hosts)
            return {h.hostname: ok for h, ok in zip(hosts, up)}

    def job_status(self, since: int) -> dict | None:
        if self.job is None:
            return None
        st = self.job.status(since)
        evs = st["events"]
        if not st["running"]:
            # The "done" event is written just before pytest exits, so the poll that sees it
            # may still report running; the final poll then has no new events. Look at all.
            evs = events.read(self.job.events_file, 0)[0]
        done = next((e for e in reversed(evs) if e["kind"] == "done"), None)
        if done:
            st["summary"] = read_summary(done.get("summary"))
        return st

    # --- discovery and onboarding
    def scan(self, body: dict) -> dict:
        from benchlab.discover import reconcile, scan, short_name
        subnet = str(body.get("subnet") or "").strip()
        if not subnet:
            raise ApiError("subnet is required, e.g. 192.168.1.0/24")
        try:
            import ipaddress
            if ipaddress.ip_network(subnet, strict=False).num_addresses > 4096:
                raise ApiError("subnet too large: scan a /20 or smaller")
        except ValueError as e:
            raise ApiError(str(e)) from None
        if not self.scan_lock.acquire(blocking=False):
            raise ApiError("a scan is already running", HTTPStatus.CONFLICT)
        try:
            found = scan(subnet, timeout=float(body.get("timeout") or 0.5))
        finally:
            self.scan_lock.release()
        hosts = inventory.load()
        changes = reconcile(found, hosts)
        if changes:
            inventory.save(hosts)
        known_ips = {h.ip for h in hosts}
        known_macs = {h.mac for h in hosts if h.mac}
        known_names = {h.hostname for h in hosts}
        return {"changes": changes, "found": [
            {**asdict(f), "os_guess": f.os_guess,
             "known": f.ip in known_ips or f.mac in known_macs or short_name(f.hostname) in known_names}
            for f in found]}

    def add_host(self, body: dict) -> dict:
        from benchlab.discover import remote_hostname, short_name
        from benchlab.remote.onboarding import onboard_with_password
        ip, user, password = (str(body.get(k) or "").strip() for k in ("ip", "user", "password"))
        os_ = body.get("os")
        if os_ not in ("linux", "windows"):
            raise ApiError("os must be linux or windows")
        display = body.get("display") or ("x11" if os_ == "linux" else "desktop")
        if display not in (("x11", "drm") if os_ == "linux" else ("desktop", "console")):
            raise ApiError(f"display {display!r} is not valid for {os_}")
        if not (ip and user and password):
            raise ApiError("IP, username and password are required")
        host = Host(hostname=short_name(str(body.get("found_hostname") or ip)), ip=ip, os=os_,
                    user=user, display=display, port=int(body.get("port") or 22),
                    mac=str(body.get("mac") or ""))
        try:
            onboard_with_password(host, password, install_sudoers=bool(body.get("sudoers")) and os_ == "linux")
        except Exception as e:  # noqa: BLE001 - shown to the user, as in the CLI
            raise ApiError(f"onboarding failed: {e}") from None
        host.hostname = str(body.get("name") or "").strip() or remote_hostname(host) or ip
        if not host.mac:
            from benchlab.net import mac_for_ip
            host.mac = mac_for_ip(ip)
        inventory.upsert(host)
        return {"host": asdict(host)}

    def remove_host(self, body: dict) -> dict:
        if self.job and self.job.running and body.get("hostname") in self.job.plan:
            raise ApiError("that host is part of the running job", HTTPStatus.CONFLICT)
        return {"removed": inventory.remove(str(body.get("hostname") or ""))}

    # --- runs
    def start(self, body: dict) -> dict:
        plan = body.get("plan") or {}
        if not isinstance(plan, dict):
            raise ApiError("plan must map hostnames to benchmark lists")
        plan = {str(h): [str(b) for b in names] for h, names in plan.items() if names}
        if not plan:
            raise ApiError("nothing to run: drop benchmarks onto at least one host")
        hosts = {h.hostname: h for h in inventory.load()}
        catalogue = benchmarks.catalogue()
        problems = []
        for name, benches in plan.items():
            if name not in hosts:
                problems.append(f"{name}: not in the inventory")
                continue
            for b in benches:
                if b not in catalogue:
                    problems.append(f"{name}: unknown benchmark {b}")
                elif hosts[name].os not in catalogue[b].os_support:
                    problems.append(f"{name}: {b} does not run on {hosts[name].os}")
        if problems:
            raise ApiError("; ".join(problems))
        runs, cooldown = _number(body, "runs", 3, 1, 100), _number(body, "cooldown", 60, 0, 3600)
        order = body.get("order") or "given"
        if order not in planning.ORDERS:
            raise ApiError(f"order must be one of {planning.ORDERS}")
        with self.lock:
            if self.job and self.job.running:
                raise ApiError("a run is already in progress", HTTPStatus.CONFLICT)
            self.job = Job(plan, runs=int(runs), cooldown=cooldown, order=order,
                           skip_reboot=bool(body.get("skip_reboot")))
        return {"started": True}

    def stop(self) -> dict:
        if self.job:
            self.job.stop()
        return {"stopping": bool(self.job)}

    # --- history
    def _session(self, name) -> Path:
        name = str(name or "")
        d = _results_root() / name
        if not SESSION_NAME.match(name) or not d.is_dir() or d.resolve().parent != _results_root().resolve():
            raise ApiError(f"no session {name!r}", HTTPStatus.NOT_FOUND)
        return d

    def _live_dir(self) -> str | None:
        return self.job.session_dir() if self.job and self.job.running else None

    def _status(self, d: Path, meta: dict | None, pending: dict) -> str:
        if self._live_dir() and Path(self._live_dir()).resolve() == d.resolve():
            return "running"
        if meta is None:
            return "complete" if (d / "summary.csv").exists() else "unknown"
        status = meta.get("status") or "unknown"
        if status == "running":
            return "interrupted"                  # nobody is running it: killed / power cut
        if status == "complete" and pending:
            return "incomplete"
        return status

    def sessions(self) -> dict:
        root = _results_root()
        out = []
        dirs = sorted((d for d in root.iterdir() if d.is_dir() and SESSION_NAME.match(d.name)),
                      reverse=True) if root.is_dir() else []
        for d in dirs:
            meta = results.read_session(d)
            pending = results.pending_cases(d) if meta else {}
            csvs = results.host_csvs(d)
            hosts = sorted((meta or {}).get("plan") or {h for h, _, _ in csvs})
            planned = sum(len(v) for v in ((meta or {}).get("plan") or {}).values()) or len(csvs)
            out.append({
                "name": d.name, "started": (meta or {}).get("started") or _name_time(d.name),
                "status": self._status(d, meta, pending), "hosts": hosts,
                "results": len(csvs), "planned": planned,
                "resumable": bool(meta and pending) and self._live_dir() is None,
            })
        return {"root": str(root), "sessions": out}

    def session(self, name) -> dict:
        d = self._session(name)
        meta = results.read_session(d)
        pending = results.pending_cases(d) if meta else {}
        csvs = results.host_csvs(d)
        stats: dict = {}
        files = ["summary.csv"] if (d / "summary.csv").exists() else []
        for host, bench, f in csvs:
            files.append(f"{host}/{f.name}")
            for metric, row in results.read_case_csv(f).items():
                runs = [row[k] for k in row if k.startswith("Run") and row[k] != ""]
                stats.setdefault(bench, {}).setdefault(metric, {})[host] = {
                    **{k: row.get(k, "") for k in results.STAT_COLUMNS}, "runs": runs}
        hosts = sorted({h for h, _, _ in csvs} | set((meta or {}).get("plan") or {}))
        return {
            "name": d.name, "path": str(d), "meta": meta or {},
            "status": self._status(d, meta, pending), "pending": pending,
            "summary": results.summary_rows(d), "stats": stats, "files": files,
            "devices": {h: results.read_device(d / h) for h in hosts},
            "noisy_cv": results.NOISY_CV,
            "resumable": bool(meta and pending) and self._live_dir() is None,
        }

    def download(self, query: dict) -> Download:
        d = self._session(query.get("session", [""])[0])
        rel = query.get("file", [""])[0]
        f = (d / rel).resolve()
        if f.suffix != ".csv" or not f.is_file() or d.resolve() not in f.parents:
            raise ApiError("no such file", HTTPStatus.NOT_FOUND)
        return Download(f)

    def resume(self, body: dict) -> dict:
        d = self._session(body.get("session"))
        meta = results.read_session(d)
        if not meta or not meta.get("plan"):
            raise ApiError("this session can't be resumed: it has no session.yaml "
                           "(it was started by an older benchlab)")
        pending = results.pending_cases(d)
        if not pending:
            raise ApiError("nothing to resume: every benchmark has a result")
        hosts = {h.hostname for h in inventory.load()}
        if missing := [h for h in meta["plan"] if h not in hosts]:
            raise ApiError(f"not in the inventory any more: {', '.join(missing)}")
        with self.lock:
            if self.job and self.job.running:
                raise ApiError("a run is already in progress", HTTPStatus.CONFLICT)
            self.job = Job(meta["plan"], runs=int(meta.get("runs", 3)), resume=d)
        return {"started": True, "pending": pending}

    # --- your own benchmarks
    def save_benchmark(self, body: dict) -> dict:
        entry = body.get("entry")
        try:
            b = benchmarks.save_local(entry, replace=body.get("replace") or None)
        except (ValueError, TypeError) as e:
            raise ApiError(str(e)) from None
        return {"saved": b.name, "file": str(benchmarks.LOCAL_CATALOGUE)}

    def delete_benchmark(self, body: dict) -> dict:
        name = str(body.get("name") or "")
        if not benchmarks.delete_local(name):
            raise ApiError(f"{name!r} is not one of your benchmarks", HTTPStatus.NOT_FOUND)
        return {"deleted": name}

    def test_parser(self, body: dict) -> dict:
        from benchlab.benchmarks.custom import build_parser
        try:
            parser = build_parser(body.get("parser"))
            return {"metrics": parser.parse(str(body.get("sample") or ""))}
        except (ValueError, KeyError, TypeError, re.error) as e:
            raise ApiError(f"parser: {e}") from None

    def check_source(self, body: dict) -> dict:
        from benchlab.benchmarks.custom import Custom
        raw = str(body.get("path") or "").strip()
        if not raw:
            raise ApiError("give a folder or file on this computer")
        p = Custom.resolve_source(raw)
        if not p.exists():
            return {"exists": False, "path": str(p)}
        files = [p] if p.is_file() else [f for f in p.rglob("*") if f.is_file()]
        return {"exists": True, "path": str(p), "is_dir": p.is_dir(), "files": len(files),
                "mb": round(sum(f.stat().st_size for f in files) / 1e6, 1),
                "names": sorted(f.name for f in p.iterdir())[:12] if p.is_dir() else [p.name]}


def _name_time(name: str) -> str:
    """20261216-174527 -> 2026-12-16 17:45:27 (folder names of sessions)."""
    m = re.match(r"(\d{4})(\d\d)(\d\d)-(\d\d)(\d\d)(\d\d)", name)
    return f"{m[1]}-{m[2]}-{m[3]} {m[4]}:{m[5]}:{m[6]}" if m else ""


def _number(body: dict, key: str, default: float, lo: float, hi: float) -> float:
    try:
        v = float(body.get(key, default))
    except (TypeError, ValueError):
        raise ApiError(f"{key} must be a number") from None
    if not lo <= v <= hi:
        raise ApiError(f"{key} must be between {lo:g} and {hi:g}")
    return v


def _results_root() -> Path:
    from benchlab.results import RESULTS_ROOT
    return RESULTS_ROOT


# ============================================================ HTTP
class Handler(BaseHTTPRequestHandler):
    app: App                                   # set by make_server
    server_version = "benchlab-gui"

    def log_message(self, fmt, *args):         # quiet: the terminal is for errors only
        pass

    # --- plumbing
    def _send(self, status: int, body: bytes, ctype: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, data, status: int = 200) -> None:
        self._send(status, json.dumps(data, default=str).encode(), "application/json")

    def _local_request(self) -> bool:
        host = (self.headers.get("Host") or "").rsplit(":", 1)[0]
        if host not in LOCAL_NAMES:
            return False
        origin = self.headers.get("Origin")
        return origin is None or urlparse(origin).hostname in {"127.0.0.1", "localhost", "::1"}

    def _body(self) -> dict:
        if (self.headers.get("Content-Type") or "").split(";")[0].strip() != "application/json":
            raise ApiError("expected application/json", HTTPStatus.UNSUPPORTED_MEDIA_TYPE)
        n = int(self.headers.get("Content-Length") or 0)
        try:
            data = json.loads(self.rfile.read(n) or b"{}")
        except json.JSONDecodeError:
            raise ApiError("invalid JSON") from None
        if not isinstance(data, dict):
            raise ApiError("expected a JSON object")
        return data

    def _dispatch(self, routes: dict) -> None:
        if not self._local_request():
            return self._json({"error": "forbidden"}, HTTPStatus.FORBIDDEN)
        url = urlparse(self.path)
        handler = routes.get(url.path)
        try:
            if handler is None:
                if self.command == "GET":
                    return self._static(url.path)
                raise ApiError("not found", HTTPStatus.NOT_FOUND)
            result = handler(url)
            if isinstance(result, Download):
                self.send_response(200)
                data = result.path.read_bytes()
                self.send_header("Content-Type", result.ctype)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Content-Disposition", f'attachment; filename="{result.path.name}"')
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                self.wfile.write(data)
                return
            self._json(result)
        except ApiError as e:
            self._json({"error": str(e)}, e.status)
        except Exception as e:  # noqa: BLE001 - keep serving, report the problem
            self._json({"error": f"{type(e).__name__}: {e}"}, HTTPStatus.INTERNAL_SERVER_ERROR)

    def _static(self, path: str) -> None:
        name = "index.html" if path in ("", "/") else path.removeprefix("/static/")
        f = (STATIC / name).resolve()
        if f.parent != STATIC.resolve() or not f.is_file():
            return self._json({"error": "not found"}, HTTPStatus.NOT_FOUND)
        self._send(200, f.read_bytes(), CONTENT_TYPES.get(f.suffix, "application/octet-stream"))

    # --- routes
    def do_GET(self):
        a = self.app
        self._dispatch({
            "/api/state": lambda u: a.state(),
            "/api/hosts/status": lambda u: a.host_status(),
            "/api/job": lambda u: a.job_status(int(parse_qs(u.query).get("since", ["0"])[0])),
            "/api/sessions": lambda u: a.sessions(),
            "/api/session": lambda u: a.session(parse_qs(u.query).get("name", [""])[0]),
            "/api/download": lambda u: a.download(parse_qs(u.query)),
        })

    def do_POST(self):
        a = self.app
        self._dispatch({
            "/api/scan": lambda u: a.scan(self._body()),
            "/api/hosts": lambda u: a.add_host(self._body()),
            "/api/hosts/remove": lambda u: a.remove_host(self._body()),
            "/api/run": lambda u: a.start(self._body()),
            "/api/stop": lambda u: (self._body(), a.stop())[1],
            "/api/resume": lambda u: a.resume(self._body()),
            "/api/benchmarks": lambda u: a.save_benchmark(self._body()),
            "/api/benchmarks/delete": lambda u: a.delete_benchmark(self._body()),
            "/api/benchmarks/test": lambda u: a.test_parser(self._body()),
            "/api/benchmarks/source": lambda u: a.check_source(self._body()),
        })


class Server(ThreadingHTTPServer):
    def handle_error(self, request, client_address):
        if isinstance(sys.exc_info()[1], ConnectionError):
            return                               # the browser closed the tab mid-reply
        super().handle_error(request, client_address)


def make_server(port: int = 8765, host: str = "127.0.0.1") -> ThreadingHTTPServer:
    handler = type("BoundHandler", (Handler,), {"app": App()})
    server = Server((host, port), handler)
    server.daemon_threads = True
    return server


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--no-browser", action="store_true", help="don't open a browser tab")
    args = ap.parse_args(argv)

    server = make_server(args.port)
    url = f"http://127.0.0.1:{server.server_address[1]}/"
    print(f"benchlab GUI on {url}  (Ctrl+C to quit)", flush=True)
    if not args.no_browser:
        threading.Timer(0.5, webbrowser.open, [url]).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        job = server.RequestHandlerClass.app.job
        if job and job.running:
            # Leave it running: a long benchmark session shouldn't die with the window.
            print(f"\nA run is still in progress (pid {job.proc.pid}); it continues in the "
                  f"background.\nOutput: {job.output_file}", flush=True)
        server.server_close()


if __name__ == "__main__":
    main()
