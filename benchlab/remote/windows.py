"""WindowsWorker: PowerShell over the OpenSSH Server built into Windows 10/11.

How commands are sent
    Every command is a PowerShell script, sent as
    `powershell -NoProfile -NonInteractive -ExecutionPolicy Bypass -EncodedCommand <base64>`.
    The base64 (of UTF-16LE text) needs no quoting, and works whether sshd's default shell
    is cmd.exe or PowerShell. Scripts must stay compatible with Windows PowerShell 5.1:
    no `&&`, `||`, `??`, `?.` or ternaries.

Files
    Small files travel as base64 inside commands, so Windows paths need no translation and
    no SFTP is needed for scripts and registry.json. Larger uploads (benchmark packages, see
    Worker.put_dir) go over SFTP, which Windows OpenSSH Server enables by default; if SFTP is
    unavailable they fall back to base64 chunks (slow: ~1 KB per command). Large downloads
    (run logs) are tarred first with the tar.exe that ships with Windows 10+.

Benchmark passes (`host.display`)
    desktop (default)  GUI/DirectX benchmarks must run in the logged-in desktop session, not
                       the SSH session. Each pass runs as a one-off scheduled task for the
                       interactive user (needs autologon; see README 3a).
    console            run directly in the SSH session (CLI/compute benchmarks only).

Reboots
    sysprep.ps1 calls `shutdown.exe /r /t 5`. Windows OpenSSH kills a session's processes
    when the session ends, so a "detached" process wouldn't survive, but a reboot scheduled
    with shutdown.exe is owned by Windows itself.
"""
from __future__ import annotations

import base64
import ntpath
import re
import time
import uuid
from functools import cached_property
from pathlib import Path

from fabric import Connection
from paramiko import SFTPClient, SSHException

from benchlab.inventory import CONTROLLER_KEY, PROJECT_ROOT, Host
from benchlab.remote.base import CmdResult, RemoteError, Worker

SYSPREP = PROJECT_ROOT / "scripts" / "sysprep.ps1"

# cmd.exe (sshd's default shell unless changed) accepts at most 8191 characters per command.
MAX_COMMAND_CHARS = 8000
UPLOAD_CHUNK_BYTES = 1024          # base64 twice (data, then the script) ~ x3.6: stays under the limit
SFTP_MIN_BYTES = 64 * 1024         # uploads at least this big use SFTP


# Prints the path of the sftp-server.exe next to the running sshd.exe, or nothing.
SFTP_SERVER = r"""$sshd = (Get-CimInstance Win32_Service -Filter "Name='sshd'").PathName
if ($sshd -match '^"?(.+?)\\sshd\.exe') {
    $exe = Join-Path $Matches[1] 'sftp-server.exe'
    if (Test-Path -LiteralPath $exe) { $exe }
}"""


def sftp_path(windows_path: str) -> str:
    r"""C:\Users\bench\x -> /C:/Users/bench/x (the form Windows OpenSSH's SFTP server expects)."""
    p = windows_path.replace("\\", "/")
    return p if p.startswith("/") else "/" + p


# ---------------------------------------------------------------- PowerShell helpers
def ps_quote(s: str) -> str:
    """PowerShell single-quoted string literal (no variable expansion)."""
    return "'" + str(s).replace("'", "''") + "'"


# Runs before every script: stop on cmdlet errors, no progress bars (they arrive as CLIXML
# noise on stderr), UTF-8 output where a console exists.
_PREAMBLE = """$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
try { [Console]::OutputEncoding = [Text.Encoding]::UTF8 } catch {}
$global:LASTEXITCODE = 0
"""

# Errors -> one plain line on stderr + exit 1. A native program's failure keeps its exit code.
_WRAPPER = """try {{
{script}
}} catch {{
    [Console]::Error.WriteLine($_.ToString())
    exit 1
}}
if ($LASTEXITCODE) {{ exit $LASTEXITCODE }}
"""


def wrap_script(script: str) -> str:
    return _PREAMBLE + _WRAPPER.format(script=script)


def encode_command(script: str) -> str:
    """Full command line for one PowerShell script."""
    b64 = base64.b64encode(wrap_script(script).encode("utf-16-le")).decode("ascii")
    cmd = f"powershell -NoProfile -NonInteractive -ExecutionPolicy Bypass -EncodedCommand {b64}"
    if len(cmd) > MAX_COMMAND_CHARS:
        raise RemoteError(f"PowerShell script too long for one command ({len(cmd)} chars); "
                          f"upload it as a file instead")
    return cmd


_CLIXML_TEXT = re.compile(r'<S S="Error">(.*?)</S>', re.S)


def clean_stderr(text: str) -> str:
    """PowerShell sometimes reports errors as CLIXML; turn that back into plain text."""
    if not text.lstrip().startswith("#< CLIXML"):
        return text
    parts = [p.replace("_x000D__x000A_", "\n") for p in _CLIXML_TEXT.findall(text)]
    return "".join(parts).strip() + "\n"


# Written into every run dir. cmd.ps1 holds the benchmark's own command; pass.ps1 runs it with
# all output in stdout.log and the exit code in exitcode.txt (cmd.exe redirection keeps the
# bytes as-is; PowerShell's own `>` would write UTF-16).
CMD_PS1 = """try {{ [Console]::OutputEncoding = [Text.Encoding]::UTF8 }} catch {{}}
$global:LASTEXITCODE = 0
{command}
exit $LASTEXITCODE
"""

PASS_PS1 = """Set-Location -LiteralPath $PSScriptRoot
cmd.exe /c "powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File cmd.ps1 > stdout.log 2>&1"
$code = $LASTEXITCODE
Set-Content -LiteralPath exitcode.txt -Value $code -Encoding ascii
exit $code
"""


# Ends a pass that ran into its time limit. Stopping the task ends only the program it started
# (conhost), not the benchmark below it, so the processes are ended from the pass script down.
STOP_PASS = """Get-CimInstance Win32_Process -Filter "Name='powershell.exe'" |
    Where-Object {{ $_.CommandLine -and $_.CommandLine.Contains({path}) }} |
    ForEach-Object {{ cmd.exe /c "taskkill /T /F /PID $($_.ProcessId) >nul 2>&1" }}
Stop-ScheduledTask -TaskName {task}
$global:LASTEXITCODE = 0
"""


# Device facts for the summary (key=value lines).
WINDOWS_FACTS = """$os = Get-CimInstance Win32_OperatingSystem
$cs = Get-CimInstance Win32_ComputerSystem
$gpu = @(Get-CimInstance Win32_VideoController | Where-Object { $_.Name -notmatch 'Basic Display|Remote' })
'Model=' + $cs.Manufacturer + ' ' + $cs.Model
'OS=' + $os.Caption + ' ' + $os.Version
'Kernel=' + $os.BuildNumber
'CPU=' + (Get-CimInstance Win32_Processor | Select-Object -First 1).Name + ' (' + $cs.NumberOfLogicalProcessors + ' threads)'
if ($gpu.Count) { 'GPU=' + (($gpu | ForEach-Object { $_.Name }) -join '; '); 'Driver=' + (($gpu | ForEach-Object { $_.DriverVersion }) -join '; ') }
'RAM=' + [int][Math]::Round($cs.TotalPhysicalMemory / 1GB) + ' GB'
"""


class WindowsWorker(Worker):
    _FACTS_SCRIPT = WINDOWS_FACTS
    def __init__(self, host: Host, key: Path = CONTROLLER_KEY, *, poll: float = 5):
        super().__init__(host)
        self.key = key
        self.poll = poll
        self.desktop = host.display != "console"
        self._conn: Connection | None = None

    # ------------------------------------------------------------------ connection
    @property
    def conn(self) -> Connection:
        if self._conn is None:
            self._conn = Connection(
                self.host.address, user=self.host.user, port=self.host.port, connect_timeout=10,
                connect_kwargs={"key_filename": str(self.key), "look_for_keys": False,
                                "allow_agent": False},
            )
        return self._conn

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    def _exec(self, command_line: str, timeout: float | None) -> CmdResult:
        """Send one command line; the only method that touches SSH (tests replace it)."""
        r = self.conn.run(command_line, hide=True, warn=True, timeout=timeout, in_stream=False)
        return CmdResult(r.stdout, clean_stderr(r.stderr), r.exited)

    # ------------------------------------------------------------------ commands
    def run(self, cmd: str, *, timeout: float | None = None, check: bool = True) -> CmdResult:
        """Run a PowerShell script."""
        res = self._exec(encode_command(cmd), timeout)
        self._log_result(cmd, res)
        if check and not res.ok:
            raise RemoteError(f"[{self.host.hostname}] PowerShell exited {res.exit_code}:\n"
                              f"{cmd}\n---\n{res.stderr or res.stdout}")
        return res

    def sudo(self, cmd: str, *, timeout: float | None = None, check: bool = True) -> CmdResult:
        # SSH sessions of local administrators already run elevated on Windows.
        return self.run(cmd, timeout=timeout, check=check)

    def run_pass(self, cmd: str, cwd: str, *, timeout: float) -> int:
        """`cmd` is PowerShell. Note: `& 'x.exe'` does not wait for GUI programs; use
        `Start-Process -Wait` for those (see benchmarks/winsat.py)."""
        self.make_dir(cwd)
        self.write_text(self.join(cwd, "cmd.ps1"), CMD_PS1.format(command=cmd))
        self.write_text(self.join(cwd, "pass.ps1"), PASS_PS1)
        if self.desktop:
            return self._run_pass_desktop(cwd, timeout)
        return self._run_pass_console(cwd, timeout)

    def _run_pass_console(self, cwd: str, timeout: float) -> int:
        pass_ps1 = self.join(cwd, "pass.ps1")
        script = f"""
$p = Start-Process powershell.exe -NoNewWindow -PassThru -ArgumentList @(
    '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File', ('"' + {ps_quote(pass_ps1)} + '"'))
$null = $p.Handle   # makes ExitCode available after exit
if (-not $p.WaitForExit({int(timeout * 1000)})) {{
    taskkill.exe /T /F /PID $p.Id | Out-Null
    exit 124
}}
exit $p.ExitCode
"""
        return self.run(script, timeout=timeout + 120, check=False).exit_code

    def _run_pass_desktop(self, cwd: str, timeout: float) -> int:
        self.wait_for_desktop()
        task = f"benchlab-{uuid.uuid4().hex[:8]}"
        pass_ps1 = self.join(cwd, "pass.ps1")
        # conhost --headless: no console window at all. -WindowStyle Hidden alone shows one for a
        # moment, which can take the focus away from a full-screen program.
        self.run(f"""
$action = New-ScheduledTaskAction -Execute 'conhost.exe' -Argument ('--headless powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -WindowStyle Hidden -File "' + {ps_quote(pass_ps1)} + '"')
$principal = New-ScheduledTaskPrincipal -UserId ($env:USERDOMAIN + '\\' + $env:USERNAME) -LogonType Interactive -RunLevel Highest
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Seconds {int(timeout) + 60})
Register-ScheduledTask -TaskName {ps_quote(task)} -Action $action -Principal $principal -Settings $settings -Force | Out-Null
Start-ScheduledTask -TaskName {ps_quote(task)}
""")
        exitcode_file = self.join(cwd, "exitcode.txt")
        try:
            return wait_for_task(lambda: self._task_status(task, exitcode_file),
                                 timeout=timeout, poll=self.poll,
                                 stop=lambda: self.run(STOP_PASS.format(path=ps_quote(pass_ps1), task=ps_quote(task)),
                                                       check=False))
        finally:
            self.run(f"Unregister-ScheduledTask -TaskName {ps_quote(task)} -Confirm:$false",
                     check=False)

    def _task_status(self, task: str, exitcode_file: str) -> tuple[str, str, str]:
        out = self.run(f"""
$t = Get-ScheduledTask -TaskName {ps_quote(task)} -ErrorAction SilentlyContinue
$i = Get-ScheduledTaskInfo -TaskName {ps_quote(task)} -ErrorAction SilentlyContinue
$code = ''
if (Test-Path -LiteralPath {ps_quote(exitcode_file)}) {{ $code = (Get-Content -LiteralPath {ps_quote(exitcode_file)} -Raw).Trim() }}
'{{0}}|{{1}}|{{2}}' -f $t.State, $code, $i.LastTaskResult
""").stdout.strip()
        state, code, last = (out.split("|") + ["", "", ""])[:3]
        return state, code, last

    def desktop_user(self) -> str:
        """Who is logged in on the console ('DOMAIN\\user'), or '' if nobody."""
        return self.run("$u = (Get-CimInstance Win32_ComputerSystem).UserName; if ($u) { $u }"
                        ).stdout.strip()

    def wait_for_desktop(self, timeout: float = 300) -> None:
        """Desktop passes need this user logged in (autologon); wait for it after a reboot."""
        deadline = time.monotonic() + timeout
        while True:
            who = self.desktop_user()
            if who.lower().split("\\")[-1] == self.host.user.lower():
                return
            if time.monotonic() > deadline:
                raise RemoteError(
                    f"{self.host.hostname}: desktop benchmarks need {self.host.user!r} logged in "
                    f"on the console (logged in: {who or 'nobody'}). Set up autologon (README 3a "
                    f"step 6), or use display: console for non-GUI benchmarks.")
            time.sleep(self.poll)

    # ------------------------------------------------------------------ files
    def join(self, *parts: str) -> str:
        return ntpath.join(*parts)

    def write_text(self, remote: str, text: str) -> None:
        self.put_bytes(remote, text.replace("\r\n", "\n").replace("\n", "\r\n").encode("utf-8"))

    def put(self, local: Path | str, remote: str) -> None:
        local = Path(local)
        if local.stat().st_size >= SFTP_MIN_BYTES:
            try:
                self._sftp_put(local, remote)
                return
            except Exception as e:  # noqa: BLE001 - SSHException, IOError, EOFError...
                self.log.warning("SFTP upload to %s failed (%s); falling back to base64 "
                                 "chunks, which is slow for big files", self.host.hostname, e)
        self.put_bytes(remote, local.read_bytes())

    def _sftp_put(self, local: Path, remote: str) -> None:
        """Windows OpenSSH's SFTP takes C:\\x\\y as /C:/x/y."""
        try:
            self.conn.put(str(local), sftp_path(remote))
        except (EOFError, SSHException):
            # The server refused to start SFTP. With OpenSSH from Microsoft's .msi, sshd doesn't
            # find sftp-server.exe unless its folder was added to PATH, so start it by its path.
            exe = self.run(SFTP_SERVER).stdout.strip()
            if not exe:
                raise
            channel = self.conn.transport.open_session()
            channel.exec_command(f'"{exe}"')
            with SFTPClient(channel) as sftp:
                sftp.put(str(local), sftp_path(remote))

    def put_bytes(self, remote: str, data: bytes) -> None:
        q = ps_quote(remote)
        self.run(f"[IO.File]::WriteAllBytes({q}, [byte[]]@())")       # create / truncate
        for i in range(0, len(data), UPLOAD_CHUNK_BYTES):
            chunk = base64.b64encode(data[i:i + UPLOAD_CHUNK_BYTES]).decode("ascii")
            self.run(f"""
$bytes = [Convert]::FromBase64String('{chunk}')
$f = [IO.File]::Open({q}, [IO.FileMode]::Append)
try {{ $f.Write($bytes, 0, $bytes.Length) }} finally {{ $f.Close() }}
""")

    def get(self, remote: str, local: Path | str) -> None:
        q = ps_quote(remote)
        r = self.run(f"if (-not (Test-Path -LiteralPath {q} -PathType Leaf)) {{ exit 2 }}\n"
                     f"[Convert]::ToBase64String([IO.File]::ReadAllBytes({q}))", check=False)
        if r.exit_code == 2:
            raise FileNotFoundError(remote)
        if not r.ok:
            raise RemoteError(f"[{self.host.hostname}] could not read {remote}: {r.stderr}")
        Path(local).parent.mkdir(parents=True, exist_ok=True)
        Path(local).write_bytes(base64.b64decode("".join(r.stdout.split())))

    def exists(self, remote_path: str) -> bool:
        return self._true(f"Test-Path -LiteralPath {ps_quote(remote_path)}")

    def is_dir(self, remote_path: str) -> bool:
        return self._true(f"Test-Path -LiteralPath {ps_quote(remote_path)} -PathType Container")

    def make_dir(self, remote_path: str) -> None:
        self.run(f"New-Item -ItemType Directory -Force -Path {ps_quote(remote_path)} | Out-Null")

    def remove(self, remote_path: str) -> None:
        q = ps_quote(remote_path)
        self.run(f"if (Test-Path -LiteralPath {q}) {{ Remove-Item -LiteralPath {q} -Recurse -Force }}")

    def _archive_dir(self, remote_dir: str) -> str:
        return self.run(f"""
$archive = Join-Path $env:TEMP ('benchlab-fetch-' + [guid]::NewGuid().ToString('N') + '.tar.gz')
tar.exe -czf $archive -C {ps_quote(remote_dir)} .
$archive
""", timeout=600).stdout.strip().splitlines()[-1]

    def _extract_archive(self, archive: str, remote_dir: str) -> None:
        self.run(f"tar.exe -xzf {ps_quote(archive)} -C {ps_quote(remote_dir)}", timeout=1800)

    def _true(self, script: str) -> bool:
        return self.run(script).stdout.strip().lower() == "true"

    @cached_property
    def workdir(self) -> str:
        wd = self.join(self.run("$env:USERPROFILE").stdout.strip(), "benchlab")
        self.make_dir(wd)
        return wd

    # ------------------------------------------------------------------ system
    def boot_id(self) -> str:
        return self.run("(Get-CimInstance Win32_OperatingSystem).LastBootUpTime"
                        ".ToUniversalTime().ToString('o')").stdout.strip()

    def now(self) -> float:
        # Whole milliseconds: no decimal separator, so the machine's locale can't interfere.
        return int(self.run("[DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds()").stdout) / 1000

    def system_logs(self, since: float) -> dict[str, str]:
        out = {}
        for log in ("System", "Application"):
            r = self.run(f"""
$start = [DateTimeOffset]::FromUnixTimeSeconds({int(since)}).LocalDateTime
$events = Get-WinEvent -FilterHashtable @{{LogName = '{log}'; StartTime = $start}} -ErrorAction SilentlyContinue
if ($events) {{
    $events | Sort-Object TimeCreated | ForEach-Object {{
        '{{0:o}} {{1,-11}} {{2}} [{{3}}] {{4}}' -f $_.TimeCreated, $_.LevelDisplayName, $_.ProviderName, $_.Id, ($_.Message -replace '\\s+', ' ')
    }}
}} else {{ '-- No entries --' }}
""", check=False, timeout=120)
            out[f"{log.lower()}.log"] = r.stdout or r.stderr
        return out

    def sysinfo(self) -> str:
        queries = [
            "Get-CimInstance Win32_OperatingSystem | Format-List Caption, Version, BuildNumber, OSArchitecture, LastBootUpTime",
            "Get-CimInstance Win32_ComputerSystem | Format-List Name, Manufacturer, Model, TotalPhysicalMemory, UserName",
            "Get-CimInstance Win32_Processor | Format-List Name, NumberOfCores, NumberOfLogicalProcessors, MaxClockSpeed",
            "Get-CimInstance Win32_VideoController | Format-List Name, DriverVersion, DriverDate, VideoModeDescription, CurrentRefreshRate",
            "Get-PSDrive -PSProvider FileSystem | Format-Table Name, Used, Free -AutoSize",
        ]
        parts = []
        for q in queries:
            r = self.run(q, check=False)
            parts.append(f"> {q}\n{(r.stdout or r.stderr).strip()}\n")
        return "\n".join(parts)

    def _launch_sysprep(self) -> None:
        remote = self.join(self.workdir, "sysprep.ps1")
        self.put(SYSPREP, remote)
        self.run(f"& {ps_quote(remote)}")

    def reboot_and_wait(self, **kwargs) -> tuple[str, str]:
        ids = super().reboot_and_wait(**kwargs)
        if self.desktop:
            self.wait_for_desktop()       # autologon happens a little after sshd is up
        return ids


def wait_for_task(status, *, timeout: float, poll: float, stop, start_grace: float = 120,
                  clock=time.monotonic, sleep=time.sleep) -> int:
    """Wait for a scheduled-task pass to finish; returns its exit code (124 on timeout).

    `status()` returns (state, exit_code_text, last_task_result). The pass writes
    exitcode.txt when it ends; that is the normal way out. If the task never starts, the
    interactive user is almost certainly not logged in.
    """
    t0 = clock()
    seen_running = False
    while True:
        state, code, last = status()
        if code:
            return int(code)
        if state == "Running":
            seen_running = True
        elif seen_running:
            # Finished without writing exitcode.txt (pass.ps1 itself failed).
            return int(last) if last.lstrip("-").isdigit() and int(last) else 1
        elif clock() - t0 > start_grace:
            raise RemoteError("the benchmark task never started: is the benchmark user logged in "
                              "on the desktop? (autologon, README 3a step 6)")
        if clock() - t0 > timeout:
            stop()
            return 124
        sleep(poll)
