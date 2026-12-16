# benchlab

benchlab runs graphics benchmarks on many machines from one controller PC.
**pytest** runs on the controller and drives each worker (Linux or Windows) over **SSH**.
On every worker, each benchmark is fetched, installed and run N times, with a reboot first.
The logs come back to the controller and become one CSV per device and benchmark, plus a
summary that compares all devices.

| Status | |
|---|---|
| Linux workers (desktop X11, headless DRM) | ✅ verified on hardware (Raspberry Pi Zero 2 W) |
| Parallel execution across devices | ✅ verified by the integration tests |
| Windows 10/11 workers | ⚠️ implemented and unit-tested. Runs on real Windows in CI (console mode). Not yet run on a real Windows PC: reboot, desktop mode and WinSAT are unverified. |

**Contents:** [Usage](#part-1--usage) · [Windows setup](#32-windows-worker) ·
[Troubleshooting](#9-troubleshooting) · [Design](#part-2--design) ·
[Developer guide](#part-3--developer-guide) · [License](#license)

---

## Part 1 — Usage

### 1. Requirements

| Machine | Needs |
|---|---|
| Controller | Linux, Python ≥ 3.11.4, `ssh-keygen`, on the same network as the workers |
| Linux worker | `sshd`, a user with sudo rights, a GPU driver ([3.1](#31-linux-worker)) |
| Windows 10/11 worker | OpenSSH Server, a local administrator account, autologon ([3.2](#32-windows-worker)) |

### 2. Install the controller

```bash
cd benchlab
python3 -m venv .venv
.venv/bin/pip install -e .
source .venv/bin/activate          # in every new terminal
pytest                             # offline tests, a few seconds
```

### 3. Prepare the workers

#### 3.1 Linux worker

- `sshd` is running and you have a user with sudo rights. Onboarding sets up passwordless sudo.
- **Desktop mode (`x11`):** that user auto-logs in to a desktop on `:0`.
- **Headless mode (`drm`):** the user is in the `video` and `render` groups, and a display
  output is connected or forced on ([Troubleshooting](#9-troubleshooting)).

#### 3.2 Windows worker

Run these in **PowerShell as Administrator** on the Windows machine.

**1. A local administrator account for benchmarking.** Use a local account, not a
Microsoft account.

```powershell
$pw = Read-Host -AsSecureString "Password for bench"
New-LocalUser -Name bench -Password $pw -PasswordNeverExpires
Add-LocalGroupMember -Group Administrators -Member bench
```

**2. Install and start the OpenSSH Server.**

```powershell
Add-WindowsCapability -Online -Name OpenSSH.Server~~~~0.0.1.0
Start-Service sshd
Set-Service -Name sshd -StartupType Automatic       # start on every boot
```

Or use Settings. **Windows 11:** System → Optional features → View features → *OpenSSH
Server*. **Windows 10:** Apps → Apps & features → Optional features → Add a feature →
*OpenSSH Server*. Then set the *OpenSSH SSH Server* service to *Automatic* in `services.msc`.

**3. Open port 22.** Installing OpenSSH usually adds this rule; this adds it only if it's missing.

```powershell
if (-not (Get-NetFirewallRule -Name OpenSSH-Server-In-TCP -ErrorAction SilentlyContinue)) {
    New-NetFirewallRule -Name OpenSSH-Server-In-TCP -DisplayName 'OpenSSH Server (sshd)' `
        -Enabled True -Direction Inbound -Protocol TCP -Action Allow -LocalPort 22
}
```

**4. Keep the machine benchmark-ready.**
- **Autologon.** GUI and DirectX benchmarks run in the logged-in desktop, which must come back
  by itself after each reboot. Use Microsoft's
  [Sysinternals Autologon](https://learn.microsoft.com/sysinternals/downloads/autologon),
  which stores the password encrypted, unlike the registry `AutoAdminLogon` method.
- **No sleep:** `powercfg /change standby-timeout-ac 0`, `powercfg /change monitor-timeout-ac 0`
  and `powercfg /change hibernate-timeout-ac 0`.
- **Windows Update:** pause it, or set active hours, while benchmarks are running, so the
  machine doesn't reboot by itself.

**5. Add it from the controller** with `python -m benchlab.discover` (next section). It installs
the controller's SSH key for you.

<details><summary>Installing the key by hand instead</summary>

For administrators, OpenSSH reads keys from one shared file and **ignores**
`C:\Users\<user>\.ssh\authorized_keys`. Get the key line with `cat inventory/controller_key.pub`
on the controller, then run this on Windows:

```powershell
$file = "$env:ProgramData\ssh\administrators_authorized_keys"
Add-Content -LiteralPath $file -Value 'ssh-ed25519 AAAA...paste... benchlab-controller' -Encoding ascii
icacls.exe $file /inheritance:r /grant '*S-1-5-32-544:F' /grant '*S-1-5-18:F'   # Administrators, SYSTEM
```
</details>

**Check from the controller:**
`ssh -i inventory/controller_key bench@<windows-ip> whoami` should answer without asking for a
password.

### 4. Add workers

```bash
python -m benchlab.discover                          # scans your /24
python -m benchlab.discover --subnet 10.0.5.0/24     # or a specific subnet
python -m benchlab.discover --scan-only              # just list machines
```

For each machine, choose **`a`**dd, **`s`**kip or **`q`**uit. When you add one, it asks for:

| Prompt | Answer |
|---|---|
| OS | `linux` or `windows` (guessed from the SSH banner) |
| Username / password | The password is used **once** to install the controller's SSH key. It's never stored. |
| Linux display mode | `x11`: auto-logged-in desktop. `drm`: headless, renders straight to the GPU. |
| Windows run mode | `desktop`: the logged-in session, needed for GUI/DirectX, requires autologon. `console`: the SSH session, CLI benchmarks only. |
| Passwordless sudo (Linux) | `y`. Needed for reboots and package installs. |
| Name for this worker | Defaults to the machine's own hostname. |

Machines are saved to `inventory/hosts.yaml`. It's gitignored and contains no secrets; see
`inventory/hosts.example.yaml` for the format.

### 5. Run benchmarks

```bash
pytest -v -s --hosts rpi --benchmarks glmark2                          # one device
pytest -v --hosts all --benchmarks glmark2,glmark2-shading -n 4        # 4 devices in parallel
pytest -v --hosts win1 --benchmarks winsat                             # Windows
```

| Option | Default | Meaning |
|---|---|---|
| `--hosts` | (required) | `all`, or a comma list of names from `inventory/hosts.yaml` |
| `--benchmarks` | `glmark2` | Comma list from `benchlab/benchmarks/catalogue.yaml`. Runs in this order. |
| `--order` | `given` | `suite`: group benchmarks of the same suite so each is installed once |
| `--runs` | `3` | Passes per benchmark (columns Run1…RunN) |
| `--cooldown` | `60` | Seconds to wait between passes |
| `--skip-reboot` | off | Debug option: skip the sysprep reboot |
| `-n N` | off | Run N devices in parallel |

Each device and benchmark pair goes through four steps. If a step fails, the later steps are
skipped, **except cleanup, which always runs**. Benchmarks that don't support a host's OS are
skipped with a reason.

| Step | On the worker |
|---|---|
| `test_init` | Fetch the benchmark (git clone, download, or copy from a network share) |
| `test_setup` | Install the suite unless it's already installed, record it in `benchlab/registry.json`, then run sysprep (`sysprep.sh` / `sysprep.ps1`), which reboots once. Wait for the new boot. |
| `test_execute` | N passes with a cooldown between them. Copy **every log back**, even if a pass failed, then parse and write the CSV. |
| `test_cleanup` | Delete the run logs. Uninstall the suite **only if** the next benchmark on that device uses a different suite (e.g. 3DMark stays installed between Fire Strike and Night Raid). |

### 6. Results

Every run creates one session folder, and **each device gets its own folder**:

```
results/20261216-174527/
├── summary.csv                    all devices side by side (Avg per device)
└── rpi/
    ├── controller.log             every command run on this device + its output
    ├── sysinfo.txt                OS, CPU, RAM, GPU/driver, displays
    ├── rpi_glmark2.csv            Metric, Run1, Run2, Run3, Avg
    └── glmark2/
        ├── run_logs/run1/         stdout.log + any file the benchmark wrote
        ├── artifacts/             suite files written elsewhere (e.g. 3DMark's Documents folder)
        └── system/                OS logs for the run (Linux: journal, kernel; Windows: System, Application)
```

```csv
Metric,Run1,Run2,Run3,Avg
glmark2 Score,254.0,254.0,253.0,253.667
build use-vbo=false FPS,346.0,353.0,353.0,350.667
```

The logs are kept, so after a parser fix you can rebuild the CSVs without re-running. The old
CSV is kept as `.csv.bak`:

```bash
benchlab-reparse results/20261216-174527
```

### 7. Dry run without hardware

An inventory entry with `os: local` is a fake worker that runs on the controller, inside its
own folder. With the `selftest-*` benchmarks it exercises the whole pipeline in seconds:

```yaml
# /tmp/local.yaml
hosts:
  - {hostname: fake1, ip: 127.0.0.1, os: local, extra: {workdir: /tmp/bl/fake1}}
  - {hostname: fake2, ip: 127.0.0.1, os: local, extra: {workdir: /tmp/bl/fake2}}
```
```bash
BENCHLAB_INVENTORY=/tmp/local.yaml BENCHLAB_RESULTS=/tmp/bl/results \
  pytest -v --hosts all --benchmarks selftest-a,selftest-b --cooldown 0 -n 2
```

`selftest-a,selftest-b` also work on real Linux and Windows workers, as a quick check of
everything except the benchmark itself.

### 8. Adding benchmarks

**A variant of an existing suite** needs only a catalogue entry:

```yaml
# benchlab/benchmarks/catalogue.yaml
  - name: glmark2-terrain
    suite: glmark2
    options: {scenes: [terrain]}
```

**A new suite** is one file in `benchlab/benchmarks/`, picked up automatically. Short examples
to copy: `winsat.py` (Windows, built in) and `glmark2.py` (Linux, built from source).

```python
@register_suite("mybench")
class MyBench(Benchmark):
    parser = RegexParser([Rule(r"Score:\s*(?P<s>\d+)", {"Score": "s"})])
    os_support = ("windows",)

    def init(self, w): ...           # fetch the installer onto the worker
    def install(self, w): ...        # idempotent
    def is_installed(self, w): ...
    def run_command(self, w): ...    # one pass (bash on Linux, PowerShell on Windows)
    def uninstall(self, w): ...
```

Then add a catalogue entry with `suite: mybench`, and put a sample log plus a parse test in
`tests/unit/`.

| Benchmark output | Parser |
|---|---|
| Text | `RegexParser([Rule(pattern, {"name {group}": "value_group"})])` |
| JSON file | `JsonParser({"FPS": "results.0.fps"})`, plus `result_file = "result.json"` |
| XML file | `XmlParser({"Score": "results/result/graphicsScore"})`, plus `result_file` (e.g. 3DMark `--export`) |

On Windows, `& 'app.exe'` waits for console programs but **not** for GUI programs. Use
`Start-Process -Wait` for those. For installers on a network share, see the commented examples
in `Glmark2.init` (Linux: CIFS/NFS) and `WinSAT.init` (Windows: `net use` + `Copy-Item`).

### 9. Troubleshooting

| Symptom | Fix |
|---|---|
| `ModuleNotFoundError: rich` | Activate the venv: `source .venv/bin/activate` |
| Only unit tests ran | Add `--hosts` |
| `<host> unreachable at …` | The device is off or off the network, or `sshd` isn't running |
| A pass failed | Read `<host>/<bench>/run_logs/runN/stdout.log`, then `system/`, then `controller.log` |
| Linux DRM: "Failed to find a suitable connector" | glmark2-drm needs a connected display. Plug in an HDMI dummy plug, or force one on: on a Raspberry Pi, append `video=HDMI-A-1:1280x720@60D` to `/boot/firmware/cmdline.txt` and reboot. |
| Linux build killed / slow on small boards | Build jobs already scale to RAM. A Pi Zero 2 W takes about 30 min. |
| Windows: `Permission denied (publickey)` | The key must be in `C:\ProgramData\ssh\administrators_authorized_keys`, and `icacls` on that file must list only Administrators and SYSTEM. Then run `Restart-Service sshd`. |
| Windows: "desktop benchmarks need … logged in" | Autologon isn't working, or a different user is logged in. Fix autologon, or use run mode `console` for non-GUI benchmarks. |
| Windows: "PowerShell script too long" | A suite's `run_command` is very long. Put the logic in a `.ps1` file and upload it in `init()`. |

---

## Part 2 — Design

### Why not Kubernetes

1. **Reboots:** a pod can't cleanly reboot its host. Kubernetes restarts the pod afterwards and all test state is lost.
2. **Windows:** Kubernetes Windows nodes must run Windows Server, and Windows containers can't run GUI/DirectX benchmarks.
3. **Noise:** the kubelet and container runtime use CPU and RAM while you're measuring.

With SSH, **the state lives on the controller**. Workers reboot freely and run benchmarks
natively; the only extra thing running on them is `sshd`.

### Architecture

```mermaid
flowchart LR
  subgraph Controller
    D["discover<br/>scan + onboard"] --> INV[("hosts.yaml")]
    INV --> PY["pytest<br/>planning + steps"]
    CAT[("catalogue.yaml<br/>+ suites")] --> PY
    PY --> X{"xdist<br/>one group per host"}
    X --> P1["process: host A"]
    X --> P2["process: host B"]
    P1 & P2 --> RES[("results/&lt;session&gt;/&lt;host&gt;/")]
  end
  P1 -- "SSH: bash" --> WA["Linux worker"]
  P2 -- "SSH: PowerShell" --> WB["Windows worker"]
```

| Part | Responsibility | Extend it by |
|---|---|---|
| `Worker` (`remote/`) | How to run, copy, reboot and collect logs on one OS | One subclass per OS |
| `Benchmark` (`benchmarks/`) | How to fetch, install, run and parse one benchmark family | One file per suite; variants in YAML |
| Parsers (`parsers.py`) | Text → `{metric: value}`, pure functions | Choosing one in the suite |
| Planning (`planning.py`) | Which cases, in which order, when to uninstall | — |
| pytest layer (`tests/`) | The four steps, skip-on-failure, parallelism, logging | — |

### One case, step by step

```mermaid
sequenceDiagram
  participant C as Controller (one process per host)
  participant W as Worker
  Note over C,W: test_init
  C->>W: fetch sources / installer
  Note over C,W: test_setup
  C->>W: install unless installed, write registry.json
  C->>W: read boot id, start sysprep
  C-->>C: wait: SSH port closes, reopens, boot id differs
  Note over C,W: test_execute
  loop run 1..N
    C->>W: run_pass in runs/<bench>/runN (stdout.log)
    C-->>C: cooldown
  end
  C->>W: tar the run folders, copy back + artifacts + OS logs
  C-->>C: parse each run, write <host>_<bench>.csv
  Note over C,W: test_cleanup
  C->>W: delete runs/<bench>, uninstall if the next suite differs
```

### Parallel execution

- With `-n N`, every case carries `xdist_group(<hostname>)` and xdist's `loadgroup` scheduler
  is forced. One process owns each host and runs its steps in order, while other hosts run in
  other processes.
- xdist worker processes re-read the plain `-n N` command line, so they must set
  `config.option.loadgroup = True` themselves. Otherwise grouping silently stops working and
  one host's steps run in parallel. A regression test covers this.
- The controller creates the session folder and passes it to the workers through
  `workerinput`. It writes `summary.csv` after everything has finished.

### Key mechanisms

**Suites and benchmarks.** A *suite* is the install unit: a class registered with
`@register_suite`. A *benchmark* is a named variant of a suite in `catalogue.yaml`.
`planning.should_uninstall()` looks at the next benchmark in the host's plan, and
`--order suite` groups benchmarks by suite so each suite is installed once.

**Parsing.** Parsers are pure and tested against real logs in `tests/unit/samples/`. A missing
metric leaves a blank cell, and `Avg` is the mean of the values present. Testing against a
real log is what caught glmark2 scenes whose options contain `:` being dropped.

**Reboot detection.** Read the boot id (Linux `/proc/sys/kernel/random/boot_id`, Windows
`LastBootUpTime`), start sysprep, wait for the SSH port to close and reopen, then require a
**different** boot id. On Windows desktop mode, also wait for autologon to finish.

**Log collection** runs in a `finally:` block, so failed runs bring their logs home too. Each run
folder is tarred on the worker, copied in one transfer, and unpacked with `tarfile`'s
`filter="data"` (no `..` or absolute paths). Collection problems are logged, never raised.

**Windows specifics** (`remote/windows.py`):
- Every command is a PowerShell script sent with `-EncodedCommand`: no quoting problems, and it
  doesn't matter which default shell sshd uses. Scripts stick to Windows PowerShell 5.1 syntax.
- Files travel as base64 inside commands, in chunks that stay under cmd.exe's 8191-character
  limit. Run folders are packed with the `tar.exe` built into Windows 10+.
- **Desktop mode** runs each pass as a one-off scheduled task (`LogonType Interactive`, highest
  privileges) in the logged-in session, and polls it until `exitcode.txt` appears.
  **Console mode** runs the pass in the SSH session with a timeout and kills the whole process
  tree if needed.
- `sysprep.ps1` reboots with `shutdown.exe /r /t 5`. Windows OpenSSH kills a session's own
  processes when it ends, so a scheduled reboot is the reliable way.
- Output that depends on the machine's locale (decimals, dates) is always formatted with the
  invariant culture or as integers.

**Security.**
- Passwords are used once and never stored; later access uses `inventory/controller_key`, which is gitignored.
- The Linux sudoers rule is checked with `visudo` and staged in a private `mktemp` file. The rule itself (`NOPASSWD: ALL`) is broad.
- The Windows key file is restricted to Administrators and SYSTEM by SID, so it also works on non-English Windows.
- Fabric accepts unknown host keys (`AutoAddPolicy`), so only use benchlab on a trusted network.

### Testing

| Layer | Where | Needs |
|---|---|---|
| Parsers, CSV, reparse, planning, reboot logic, Windows worker logic + PowerShell 5.1 syntax | `tests/unit/` | nothing |
| PowerShell parse check + real execution of the Windows file operations | `tests/unit/test_windows.py` | `pwsh` (skipped if missing) |
| Whole pipeline, serial and `-n 2`, failure path | `tests/integration/` | nothing |
| Windows worker on real Windows (console mode) | CI job `windows-e2e` | GitHub Actions |
| Real devices | `tests/test_benchmarks.py --hosts …` | workers |

### Roadmap / known limits

- Run Windows on real hardware: reboot, desktop mode, WinSAT, and onboarding with a password
- Pin SSH host keys at onboarding; a narrower sudoers rule
- `wayland` display mode for glmark2
- A live progress view for `-n` runs (xdist hides `-s` output; `controller.log` has everything)

---

## Part 3 — Developer guide

**Reading order:** `tests/test_benchmarks.py` (what happens) → `benchlab/remote/base.py` (what a
worker can do) → `benchlab/benchmarks/winsat.py` or `glmark2.py` (what a suite does) →
`benchlab/planning.py` → `tests/conftest.py` (how it's wired into pytest).

```
benchlab/
├── benchlab/
│   ├── discover.py        CLI: find and onboard workers
│   ├── reparse.py         CLI: rebuild CSVs from saved logs
│   ├── inventory.py       hosts.yaml + controller key
│   ├── planning.py        cases, ordering, uninstall look-ahead (pure)
│   ├── parsers.py         Regex / Json / Xml / Multi parsers (pure)
│   ├── collect.py         bring logs and artifacts home
│   ├── results.py         CSV + summary
│   ├── net.py             port_open()
│   ├── remote/            base (interface), linux, windows, local (fake), onboarding
│   └── benchmarks/        base, catalogue.yaml, glmark2, winsat, selftest
├── tests/
│   ├── conftest.py        pytest glue (read its docstring first)
│   ├── test_benchmarks.py the four steps, run against real machines
│   ├── unit/              pure-logic tests + samples/ (real logs)
│   └── integration/       whole pipeline against fake local hosts
└── scripts/               sysprep.sh, sysprep.ps1 (run on the worker, reboot it)
```

| I want to… | Change |
|---|---|
| Add a variant of a benchmark | `benchlab/benchmarks/catalogue.yaml` |
| Add a benchmark suite | `benchlab/benchmarks/<suite>.py` + catalogue + sample log + parse test |
| Support another OS | `benchlab/remote/<os>.py` (a `Worker`), plus a branch in `get_worker()` |
| Change what a step does | `tests/test_benchmarks.py` |
| Change selection or ordering | `benchlab/planning.py` |
| Change the results layout | `benchlab/collect.py`, `benchlab/results.py` |
| Add a command-line option | `pytest_addoption` + the `opts` fixture in `tests/conftest.py` |
| Change what happens before a reboot | `scripts/sysprep.sh` / `scripts/sysprep.ps1` |

**Rules of thumb**
1. Steps only call `Worker` and `Benchmark` methods, never raw shell. That's what keeps them OS-neutral.
2. Suites may be OS-specific, but must declare it in `os_support`.
3. Every parser has a real sample log and a test.
4. Never hide output: `Worker.run()` logs everything to `controller.log`.
5. Collection never raises: a failed run still brings its logs home.
6. Quote every path: `shlex.quote` for bash, `ps_quote` for PowerShell.
7. If it can be tested with `LocalWorker` or a fake transport, test it that way, so CI covers it.

```bash
pytest                       # offline: unit + integration (what CI runs)
pytest -v -s --hosts <name> --benchmarks selftest-a,selftest-b --runs 2 --cooldown 0
                             # smoke test on a real worker: two reboots, no GPU work
```

**Contributing:** issues and pull requests are welcome. Keep `pytest` green, add a sample log
and test for parser changes, and mention the hardware you verified on.

## License

[MIT](LICENSE). benchlab doesn't include or redistribute any benchmark. Suites fetch them
onto the workers at run time, and each keeps its own license: glmark2 is GPL-3.0, WinSAT is part
of Windows, and 3DMark needs its own (Professional) license for command-line use.
