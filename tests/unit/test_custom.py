"""The `custom` suite (a benchmark from a folder on the controller) and Worker.put_dir."""
from __future__ import annotations

import os
import re
import tarfile

import pytest

from benchlab.benchmarks import catalogue
from benchlab.benchmarks.custom import Custom, build_parser
from benchlab.inventory import Host
from benchlab.remote.base import CmdResult, source_digest
from benchlab.remote.local import LocalWorker
from benchlab.remote.windows import SFTP_MIN_BYTES, sftp_path
from test_windows import FakeWindows  # same folder (pytest puts it on sys.path)

PARSER = {"regex": [{"pattern": r"^Score:\s*(?P<v>\d+)", "metrics": {"Score": "v"}}]}


def make(tmp_path, **kw):
    kw.setdefault("source", str(tmp_path / "src"))
    kw.setdefault("parser", PARSER)
    kw.setdefault("linux", {"install": "sh install.sh", "run": 'sh "$BENCH_PREFIX/b.sh"'})
    return Custom(kw.pop("name", "mine"), **kw)


@pytest.fixture
def pkg(tmp_path):
    src = tmp_path / "src"
    (src / "sub").mkdir(parents=True)
    (src / "install.sh").write_text('cp b.sh "$BENCH_PREFIX/" && echo "$BENCH_SRC" > "$BENCH_PREFIX/from"\n')
    (src / "b.sh").write_text('echo "Score: 42"; echo "$BENCH_RUN_DIR" > where\n')
    (src / "sub" / "data.bin").write_bytes(os.urandom(5000))
    return src


@pytest.fixture
def worker(tmp_path):
    return LocalWorker(Host("loc", "127.0.0.1", os="local", extra={"workdir": str(tmp_path / "w")}))


def test_example_in_catalogue_loads():
    b = catalogue()["hello-bench"]
    assert b.suite == "hello-bench" and b.os_support == ("linux", "windows", "local")
    assert b.source_path().is_dir()
    assert b.parse("Score: 1234\nTime ms: 162\n") == {"Score": 1234.0, "Time ms": 162.0}


def test_full_lifecycle_on_a_local_worker(tmp_path, pkg, worker):
    b = make(tmp_path)
    b.init(worker)
    src = b.src_dir(worker)
    assert (worker.root / src).joinpath("sub", "data.bin").read_bytes() == (pkg / "sub" / "data.bin").read_bytes()
    assert not b.is_installed(worker)
    b.install(worker)
    assert b.is_installed(worker)
    assert open(worker.join(b.suite_dir(worker), "from")).read().strip() == src   # cwd + env
    run_dir = worker.join(worker.workdir, "runs", "mine", "run1")
    assert worker.run_pass(b.run_command(worker), run_dir, timeout=30) == 0
    assert b.parse_run(__import__("pathlib").Path(run_dir)) == {"Score": 42.0}
    assert open(worker.join(run_dir, "where")).read().strip() == run_dir
    assert b.version(worker).startswith("source ")
    b.uninstall(worker)
    assert not worker.exists(src) and not worker.exists(b.suite_dir(worker))


def test_unchanged_source_is_not_copied_again_and_a_change_reinstalls(tmp_path, pkg, worker):
    b = make(tmp_path)
    b.init(worker)
    b.install(worker)
    calls = []
    worker._extract_archive = lambda *a, f=worker._extract_archive: (calls.append(a), f(*a))
    b.init(worker)
    assert calls == [] and b.is_installed(worker)             # same source: kept as is
    (pkg / "b.sh").write_text('echo "Score: 43"\n')
    os.utime(pkg / "b.sh", ns=(1, 1))                         # even with an old mtime
    b.init(worker)
    assert len(calls) == 1 and not b.is_installed(worker)     # new source: copy + reinstall


def test_single_file_source(tmp_path, worker):
    f = tmp_path / "tool.sh"
    f.write_text('echo "Score: 7"\n')
    b = make(tmp_path, source=str(f), linux={"run": 'sh "$BENCH_SRC/tool.sh"'})
    b.init(worker)
    b.install(worker)                                         # no install command: just marks it
    assert b.is_installed(worker)
    d = worker.join(worker.workdir, "runs", "x")
    assert worker.run_pass(b.run_command(worker), d, timeout=30) == 0
    assert open(worker.join(d, "stdout.log")).read() == "Score: 7\n"


def test_missing_source_is_a_clear_error(tmp_path, worker):
    with pytest.raises(FileNotFoundError, match="source not found on the controller"):
        make(tmp_path, source=str(tmp_path / "nope")).init(worker)


def test_failing_install_fails_setup(tmp_path, pkg, worker):
    b = make(tmp_path, linux={"install": "exit 5", "run": "true"})
    b.init(worker)
    with pytest.raises(Exception, match="exited 5"):
        b.install(worker)
    assert not b.is_installed(worker)


def test_digest_tracks_names_sizes_and_mtimes(tmp_path, pkg):
    d1 = source_digest(pkg)
    assert source_digest(pkg) == d1
    (pkg / "new").write_text("")
    assert source_digest(pkg) != d1


@pytest.mark.parametrize("kw, msg", [
    ({"linux": {}, "windows": {}}, "give commands"),
    ({"linux": {"install": "x"}}, "'run' is required"),
    ({"linux": {"run": "x", "instal": "y"}}, "unknown key"),
    ({"package": "a b"}, "may only use"),
    ({"package": "glmark2"}, "clashes"),
    ({"parser": {}}, "at least one"),
    ({"parser": {"csv": {}}}, "unknown kind"),
    ({"parser": {"regex": [{"pattern": "Score: (?P<s>\\d+)", "metrics": {"Score": "v"}}]}}, "no group named v"),
])
def test_bad_catalogue_entries_are_refused(tmp_path, kw, msg):
    with pytest.raises(ValueError, match=msg):
        make(tmp_path, **kw)


def test_package_shares_one_install_between_variants(tmp_path):
    a = make(tmp_path, name="a", package="tool")
    b = make(tmp_path, name="b", package="tool")
    from benchlab.planning import should_uninstall
    assert a.suite == b.suite == "tool" and not should_uninstall(a, b)


def test_parser_kinds_merge():
    p = build_parser({"regex": PARSER["regex"], "json": {"FPS": "r.fps"}})
    assert p.parse('Score: 5') == {"Score": 5.0}
    assert build_parser({"json": {"FPS": "r.fps"}}).parse('{"r": {"fps": 61.5}}') == {"FPS": 61.5}


# ----------------------------------------------------------------------------- Windows
def test_windows_commands_get_env_and_cwd(tmp_path):
    b = make(tmp_path, linux=None, windows={"install": "& .\\setup.ps1", "run": "& \"$env:BENCH_PREFIX\\b.exe\""})
    assert b.os_support == ("windows",)
    w = FakeWindows()
    b.install(w)
    install = next(s for s in w.scripts if "setup.ps1" in s)
    assert "$env:BENCH_SRC = 'C:\\Users\\bench\\benchlab\\src\\mine'" in install
    assert "$env:BENCH_PREFIX = 'C:\\Users\\bench\\benchlab\\suites\\mine'" in install
    assert "Set-Location -LiteralPath 'C:\\Users\\bench\\benchlab\\src\\mine'" in install
    run = b.run_command(w)
    assert "Set-Location" not in run and run.endswith('& "$env:BENCH_PREFIX\\b.exe"')


def test_windows_put_dir_uploads_unpacks_and_marks(tmp_path, pkg):
    w = FakeWindows(lambda s: CmdResult("", "", 0))
    w.read_text = lambda remote: None                         # nothing there yet
    sent = {}
    w._sftp_put = lambda local, remote: sent.update(remote=remote, data=local.read_bytes())
    big = pkg / "big.bin"
    big.write_bytes(os.urandom(SFTP_MIN_BYTES))               # random: archive stays big
    assert w.put_dir(pkg, r"C:\Users\bench\benchlab\src\mine")
    assert re.fullmatch(r"C:\\Users\\bench\\benchlab\\upload-\w{8}\.tar\.gz", sent["remote"])
    names = tarfile.open(fileobj=__import__("io").BytesIO(sent["data"])).getnames()
    assert {"install.sh", "sub/data.bin", "big.bin"} <= set(names)
    extract = next(s for s in w.scripts if "tar.exe -xzf" in s)
    assert "-C 'C:\\Users\\bench\\benchlab\\src\\mine'" in extract
    assert any(".benchlab-source" in s for s in w.scripts)


def test_windows_sftp_falls_back_to_chunks(tmp_path):
    w = FakeWindows()
    def boom(*a):
        raise OSError("subsystem request failed")
    w._sftp_put = boom
    f = tmp_path / "f.bin"
    f.write_bytes(b"x" * SFTP_MIN_BYTES)
    w.put(f, r"C:\x\f.bin")
    assert sum("FromBase64String" in s for s in w.scripts) == SFTP_MIN_BYTES // 1024


@pytest.mark.parametrize("found", [r"C:\Program Files\OpenSSH\sftp-server.exe", ""])
def test_windows_sftp_server_outside_path(tmp_path, monkeypatch, found):
    """OpenSSH from the .msi: the sftp subsystem doesn't start, its program does."""
    calls = []

    class Channel:
        def exec_command(self, cmd): calls.append(cmd)

    class Conn:
        transport = type("T", (), {"open_session": staticmethod(Channel)})
        def put(self, *a): raise EOFError("EOF during negotiation")

    class Client:
        def __init__(self, channel): pass
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def put(self, local, remote): calls.append(remote)

    monkeypatch.setattr("benchlab.remote.windows.SFTPClient", Client)
    w = FakeWindows(lambda s: CmdResult(found + "\r\n", "", 0))
    w._conn = Conn()
    f = tmp_path / "f"
    f.write_bytes(b"x")
    if found:
        w._sftp_put(f, r"C:\d\f")
        assert calls == [f'"{found}"', "/C:/d/f"]
    else:
        with pytest.raises(EOFError):
            w._sftp_put(f, r"C:\d\f")


def test_sftp_path():
    assert sftp_path(r"C:\Users\bench\x.tar.gz") == "/C:/Users/bench/x.tar.gz"
