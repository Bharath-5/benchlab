"""WindowsWorker without a Windows machine.

1. Logic: a scripted fake replaces the SSH transport; we check what is sent and how answers
   are interpreted (file transfer, exit codes, desktop task waiting, reboots).
2. Compatibility: every generated script is checked for syntax Windows PowerShell 5.1
   doesn't have.
3. Real PowerShell (only where `pwsh` is installed, e.g. GitHub's ubuntu runners): every
   script is run through PowerShell's own parser, and the OS-independent ones (file
   transfer, Test-Path, Remove-Item, clock) are actually executed.
"""
from __future__ import annotations

import base64
import json
import os
import posixpath
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from benchlab.benchmarks import catalogue
from benchlab.inventory import PROJECT_ROOT, Host
from benchlab.remote.base import CmdResult, RemoteError
from benchlab.remote.onboarding import WINDOWS_ADD_KEY
from benchlab.remote.windows import (
    CMD_PS1,
    MAX_COMMAND_CHARS,
    PASS_PS1,
    SFTP_SERVER,
    STOP_PASS,
    UPLOAD_CHUNK_BYTES,
    WindowsWorker,
    clean_stderr,
    encode_command,
    ps_quote,
    wait_for_task,
    wrap_script,
)

PWSH = shutil.which("pwsh")


def decode(command_line: str) -> str:
    b64 = command_line.rsplit(" ", 1)[1]
    return base64.b64decode(b64).decode("utf-16-le")


class FakeWindows(WindowsWorker):
    """Records every script; answers come from `responder(script) -> CmdResult`."""

    def __init__(self, responder=None, display="console"):
        super().__init__(Host("win", "10.0.0.9", os="windows", user="bench", display=display),
                         poll=0)
        self.scripts: list[str] = []
        self.responder = responder or (lambda s: CmdResult("", "", 0))
        self.workdir = r"C:\Users\bench\benchlab"

    def _exec(self, command_line, timeout):
        assert len(command_line) <= MAX_COMMAND_CHARS
        script = decode(command_line)
        self.scripts.append(script)
        return self.responder(script)


def ok(out=""):
    return CmdResult(out, "", 0)


# ----------------------------------------------------------------------------- 1. logic
def test_encoding_round_trip_and_quoting():
    cmd = encode_command("Write-Output 'it''s'")
    assert cmd.startswith("powershell -NoProfile -NonInteractive -ExecutionPolicy Bypass -EncodedCommand ")
    assert decode(cmd) == wrap_script("Write-Output 'it''s'")
    assert ps_quote("C:\\it's here") == "'C:\\it''s here'"


def test_too_long_script_is_refused():
    with pytest.raises(RemoteError, match="too long"):
        encode_command("x" * MAX_COMMAND_CHARS)


def test_upload_is_chunked_and_reassembles():
    data = os.urandom(UPLOAD_CHUNK_BYTES * 3 + 17)
    w = FakeWindows()
    w.put_bytes(r"C:\x\data.bin", data)
    chunks = [base64.b64decode(m) for s in w.scripts
              for m in re.findall(r"FromBase64String\('([^']*)'\)", s)]
    assert len(chunks) == 4 and b"".join(chunks) == data
    assert "WriteAllBytes('C:\\x\\data.bin', [byte[]]@())" in w.scripts[0]   # truncate first


def test_write_text_uses_crlf():
    w = FakeWindows()
    w.write_text(r"C:\x\a.ps1", "line1\nline2\n")
    payload = base64.b64decode(re.search(r"FromBase64String\('([^']*)'\)", w.scripts[1])[1])
    assert payload == b"line1\r\nline2\r\n"


def test_download_and_missing_file(tmp_path):
    blob = b"\x00\x01binary\xff"
    w = FakeWindows(lambda s: ok(base64.b64encode(blob).decode() + "\r\n"))
    w.get(r"C:\x\f.bin", tmp_path / "f.bin")
    assert (tmp_path / "f.bin").read_bytes() == blob
    w = FakeWindows(lambda s: CmdResult("", "", 2))
    with pytest.raises(FileNotFoundError):
        w.get(r"C:\x\nope", tmp_path / "nope")


def test_simple_answers_are_parsed():
    assert FakeWindows(lambda s: ok("True\r\n")).exists(r"C:\x")
    assert not FakeWindows(lambda s: ok("False\r\n")).is_dir(r"C:\x")
    assert FakeWindows(lambda s: ok("1734300000123\r\n")).now() == 1734300000.123


def test_errors_raise_with_clean_message():
    clixml = '#< CLIXML\r\n<Objs><S S="Error">Access is denied_x000D__x000A_</S></Objs>'
    assert clean_stderr(clixml) == "Access is denied\n"
    w = FakeWindows(lambda s: CmdResult("", "boom\n", 1))
    with pytest.raises(RemoteError, match="boom"):
        w.run("Get-Item nope")
    assert w.run("Get-Item nope", check=False).exit_code == 1


def test_console_pass_writes_scripts_and_returns_exit_code():
    w = FakeWindows(lambda s: CmdResult("", "", 3) if "Start-Process" in s else ok())
    assert w.run_pass("& 'bench.exe' --quick", r"C:\b\runs\x\run1", timeout=60) == 3
    uploaded = "".join(base64.b64decode(m).decode() for s in w.scripts
                       for m in re.findall(r"FromBase64String\('([^']*)'\)", s))
    assert "& 'bench.exe' --quick" in uploaded and "exitcode.txt" in uploaded
    assert "WaitForExit(60000)" in w.scripts[-1]


def test_desktop_pass_runs_as_scheduled_task_and_unregisters():
    polls = iter(["Running||267009", "Running||267009", "Ready|0|0"])

    def responder(s):
        if "Win32_ComputerSystem" in s:
            return ok("WIN\\bench\r\n")
        if "Get-ScheduledTaskInfo" in s:
            return ok(next(polls) + "\r\n")
        return ok()

    w = FakeWindows(responder, display="desktop")
    assert w.run_pass("winsat.exe formal", r"C:\b\runs\w\run1", timeout=600) == 0
    register = next(s for s in w.scripts if "Register-ScheduledTask" in s)
    assert "-LogonType Interactive" in register and "-RunLevel Highest" in register
    assert "Unregister-ScheduledTask" in w.scripts[-1]


def test_desktop_pass_needs_logged_in_user():
    w = FakeWindows(lambda s: ok("") if "Win32_ComputerSystem" in s else ok(), display="desktop")
    with pytest.raises(RemoteError, match="autologon"):
        w.wait_for_desktop(timeout=0)


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += 10


@pytest.mark.parametrize("answers, expected", [
    (["Ready|0|0"], 0),                                     # finished before the first poll
    (["Queued||", "Running||", "Ready|5|5"], 5),            # normal: exit code from the file
    (["Running||", "Ready||2147942402"], 2147942402),       # ended without exitcode.txt
])
def test_wait_for_task(answers, expected):
    clock, it = Clock(), iter(answers)
    assert wait_for_task(lambda: tuple(next(it).split("|")), timeout=1000, poll=1,
                         stop=lambda: None, clock=clock, sleep=clock.sleep) == expected


def test_wait_for_task_timeout_stops_task():
    clock, stopped = Clock(), []
    rc = wait_for_task(lambda: ("Running", "", ""), timeout=50, poll=1,
                       stop=lambda: stopped.append(1), clock=clock, sleep=clock.sleep)
    assert rc == 124 and stopped


def test_wait_for_task_never_starting_explains_autologon():
    clock = Clock()
    with pytest.raises(RemoteError, match="autologon"):
        wait_for_task(lambda: ("Ready", "", "267011"), timeout=1000, poll=1, stop=lambda: None,
                      start_grace=30, clock=clock, sleep=clock.sleep)


def test_reboot_waits_for_desktop_login(monkeypatch):
    calls = []
    monkeypatch.setattr("benchlab.remote.base.Worker.reboot_and_wait", lambda self, **k: ("a", "b"))
    w = FakeWindows(display="desktop")
    monkeypatch.setattr(w, "wait_for_desktop", lambda: calls.append("desktop"))
    assert w.reboot_and_wait() == ("a", "b") and calls == ["desktop"]


# ----------------------------------------------------------------------------- 2. 5.1 syntax
def every_script() -> dict[str, str]:
    """Every PowerShell text benchlab can send to Windows."""
    def responder(s):
        if "Win32_ComputerSystem).UserName" in s:
            return ok("WIN\\bench")
        if "Get-ScheduledTaskInfo" in s:
            return ok("Ready|0|0")
        if "ToUnixTimeMilliseconds" in s:
            return ok("1")
        if "ReadAllBytes" in s:
            return ok(base64.b64encode(json.dumps({}).encode()).decode())
        return ok("True")

    w = FakeWindows(responder, display="desktop")
    w.put_bytes(r"C:\a", b"x")
    w.get(r"C:\a", Path(os.devnull))
    w.exists("C:\\")
    w.is_dir("C:\\")
    w.make_dir(r"C:\d")
    w.remove(r"C:\d")
    w._archive_dir(r"C:\d")
    w._extract_archive(r"C:\a.tar.gz", r"C:\d")
    w.boot_id()
    w.now()
    w.system_logs(0)
    w.sysinfo()
    w.desktop_user()
    w.run_pass("x", r"C:\r", timeout=5)          # desktop: scheduled task
    w.desktop = False
    w.run_pass("x", r"C:\r", timeout=5)          # console: Start-Process
    scripts = {f"worker-{i}": s for i, s in enumerate(w.scripts)}
    scripts |= {"CMD_PS1": CMD_PS1.format(command="exit 0"), "PASS_PS1": PASS_PS1,
                "sftp_server": SFTP_SERVER,
                "stop_pass": STOP_PASS.format(path=ps_quote(r"C:\r\pass.ps1"), task="'t'"),
                "sysprep.ps1": (PROJECT_ROOT / "scripts" / "sysprep.ps1").read_text(),
                "onboarding": wrap_script(WINDOWS_ADD_KEY.format(key="'ssh-ed25519 AAAA x'"))}
    for name, b in catalogue().items():
        if "windows" in b.os_support:
            scripts[f"bench-{name}"] = b.run_command(w)
            if cmd := getattr(b, "commands", {}).get("windows", {}).get("install"):
                scripts[f"bench-{name}-install"] = b._with_env(w, cmd, cwd=r"C:\s")
    return scripts


@pytest.mark.parametrize("name, script", every_script().items())
def test_no_syntax_missing_from_windows_powershell_5_1(name, script):
    code = re.sub(r"'[^']*'", "''", script)          # ignore single-quoted string contents
    for token in ("&&", "||", "??", "?."):
        assert token not in code, f"{name}: '{token}' needs PowerShell 7"


# ----------------------------------------------------------------------------- 3. real pwsh
needs_pwsh = pytest.mark.skipif(PWSH is None, reason="pwsh not installed")


@needs_pwsh
def test_every_script_parses_in_real_powershell(tmp_path):
    scripts = every_script()
    for name, s in scripts.items():
        (tmp_path / f"{name}.ps1").write_text(s)
    check = ("$bad = @(); Get-ChildItem *.ps1 | ForEach-Object { $e = $null; "
             "[void][Management.Automation.Language.Parser]::ParseFile($_.FullName, [ref]$null, [ref]$e); "
             "if ($e) { $bad += ($_.Name + ': ' + $e[0].Message) } }; $bad")
    r = subprocess.run([PWSH, "-NoProfile", "-NonInteractive", "-Command", check],
                       cwd=tmp_path, capture_output=True, text=True, timeout=120)
    assert r.returncode == 0 and r.stdout.strip() == "", r.stdout + r.stderr


class PwshWorker(WindowsWorker):
    """Runs the real generated PowerShell with local pwsh (no Windows-only cmdlets used)."""

    def __init__(self, root: Path):
        super().__init__(Host("pwsh", "127.0.0.1", os="windows", user="me", display="console"))
        self.workdir = str(root)

    def join(self, *parts):
        return posixpath.join(*parts)

    def _exec(self, command_line, timeout):
        b64 = command_line.rsplit(" ", 1)[1]
        p = subprocess.run([PWSH, "-NoProfile", "-NonInteractive", "-EncodedCommand", b64],
                           capture_output=True, text=True, timeout=timeout or 120)
        return CmdResult(p.stdout, clean_stderr(p.stderr), p.returncode)


@needs_pwsh
def test_file_operations_really_work_in_powershell(tmp_path):
    w = PwshWorker(tmp_path)
    d = w.join(str(tmp_path), "it's a dir")                      # quote + space in the path
    w.make_dir(w.join(d, "sub"))
    assert w.is_dir(d) and w.exists(d) and not w.exists(w.join(d, "nope"))

    data = os.urandom(UPLOAD_CHUNK_BYTES * 2 + 5)
    w.put_bytes(w.join(d, "blob.bin"), data)
    w.get(w.join(d, "blob.bin"), tmp_path / "back.bin")
    assert (tmp_path / "back.bin").read_bytes() == data
    with pytest.raises(FileNotFoundError):
        w.get(w.join(d, "missing"), tmp_path / "x")

    w.write_text(w.join(d, "t.txt"), "a\nb\n")
    assert (Path(d) / "t.txt").read_bytes() == b"a\r\nb\r\n"

    w.remove(d)
    assert not Path(d).exists()
    w.remove(d)                                                   # removing twice is fine
    assert abs(w.now() - __import__("time").time()) < 60


@needs_pwsh
def test_exit_codes_really_propagate(tmp_path):
    w = PwshWorker(tmp_path)
    assert w.run("exit 5", check=False).exit_code == 5
    r = w.run("Get-Item -LiteralPath '/definitely/not/here'", check=False)
    assert r.exit_code == 1 and "not" in r.stderr.lower()
    assert w.run("'hello'").stdout.strip() == "hello"
