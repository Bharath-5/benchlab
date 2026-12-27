# benchlab

benchlab runs graphics benchmarks on many machines from one controller PC.
**pytest** runs on the controller and drives each worker (Linux or Windows) over **SSH**.
On every worker, each benchmark is copied or fetched, installed and run N times, with a
reboot first. The logs come back to the controller and become one CSV per device and
benchmark, plus a summary that compares all devices. Use it from the browser or the
command line.

![benchlab in the browser: scanned machines and inventory on the left, one lane per machine with its benchmarks on the right](docs/screenshots/overview.png)

| Status | |
|---|---|
| Linux workers (desktop X11, headless DRM) | ✅ verified on hardware (Raspberry Pi Zero 2 W) |
| Parallel execution across devices | ✅ verified by the integration tests |
| Browser GUI (schedule, live progress, history, compare) | ✅ used on a real Raspberry Pi; history, compare and the benchmark form tested on fake local devices in Chromium |
| Resume after a power cut, run statistics, device details | ✅ tested on fake local devices; resume and device details also on real Windows in CI |
| Your own benchmark from a controller folder (`suite: custom`) | ✅ tested on fake local devices, and on real Windows in CI (copy over SFTP, install, run). Not yet tried on a real Linux worker. |
| vkmark (Vulkan, Linux) | ⚠️ implemented; parser written from vkmark's output format. Not yet run on hardware (the Pi Zero 2 W has no Vulkan driver). |
| SpacePixel (Vulkan, OpenCL, Direct3D; speed and driver check) | ✅ all five run on a real Windows 11 laptop with an NVIDIA and an Intel GPU; Vulkan, OpenCL and the check also on an Intel GPU with Linux through a fake local device. ⚠️ Not yet run on a real Linux worker with a GPU, or on an AMD GPU. |
| Windows 10/11 workers | ⚠️ implemented and unit-tested. Runs on real Windows in CI (console mode). Desktop mode, reboot, WinSAT, resume and time limits tested on a real Windows 11 laptop. ⚠️ Autologon is still unverified (after the reboot, the user logged in by hand). |

**Contents:** [Quick start](#quick-start) · [Usage](#part-1--usage) ·
[Windows setup](#32-windows-worker) · [GUI](#from-the-browser-gui) · [SpacePixel](#spacepixel) ·
[Your own benchmark](#onboarding-a-new-benchmark) · [Troubleshooting](#9-troubleshooting) ·
[Design](#part-2--design) · [Developer guide](#part-3--developer-guide) · [License](#license)

### Quick start

```bash
git clone https://github.com/Bharath-5/benchlab && cd benchlab
python3 -m venv .venv && .venv/bin/pip install -e . && source .venv/bin/activate
benchlab-gui                      # opens the browser page
```

1. **Scan** your network, then drag a machine into **Inventory**. It asks for a username and
   password once ([prepare the machine first](#3-prepare-the-workers)).
2. Drag the machine onto the board, then drag benchmarks onto its lane.
3. Press **Trigger**. The results appear on the page and in `results/`.
4. Open **History** to see earlier sessions, compare two of them, or download the CSVs.

No machine to try it on? `selftest-*` and `hello-bench` also run on a
[fake local worker](#7-dry-run-without-hardware).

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

If `Add-WindowsCapability` seems stuck, let it finish or restart Windows before trying the
[.msi from Microsoft](https://github.com/PowerShell/Win32-OpenSSH/releases). It can go on in the
background, and with both installed the `sshd` service can be gone after the next restart.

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

Each machine's **MAC address** is saved with it, so a changed IP (DHCP after the sysprep reboot,
a lease that expired overnight) doesn't break a run: benchlab finds the machine again by MAC and
writes the new IP back to `hosts.yaml`. This needs the controller and workers on the same LAN
segment. Running `discover` again also refreshes moved IPs and records the MAC of machines added
before this existed. A DHCP reservation on the router is still the most robust setup.

### 5. Run benchmarks

```bash
pytest -v -s --hosts rpi --benchmarks glmark2                          # one device
pytest -v --hosts all --benchmarks glmark2,glmark2-shading -n 4        # 4 devices in parallel
pytest -v --hosts win1 --benchmarks winsat                             # Windows
pytest -v --plan plan.yaml -n 10                                       # a different list per device
```

`--hosts`/`--benchmarks` run the same list on every device. To give each device its own list,
write a plan file and pass it with `--plan` (use `-n` = number of devices to run them all at once):

```yaml
# plan.yaml: devices run in parallel, each device's list in order
hosts:
  rpi:  [glmark2, glmark2-shading]
  rpi2: [glmark2]
  win1: [winsat]
```

| Option | Default | Meaning |
|---|---|---|
| `--hosts` | (required) | `all`, or a comma list of names from `inventory/hosts.yaml` |
| `--benchmarks` | `glmark2` | Comma list from `benchlab/benchmarks/catalogue.yaml`. Runs in this order. |
| `--plan` | | YAML file with one benchmark list per device. Replaces `--hosts`/`--benchmarks`. |
| `--order` | `given` | `suite`: group benchmarks of the same suite so each is installed once |
| `--runs` | `3` | Passes per benchmark (columns Run1…RunN) |
| `--cooldown` | `60` | Seconds to wait between passes |
| `--skip-reboot` | off | Debug option: skip the sysprep reboot |
| `--resume SESSION` | | Finish an interrupted session; see [below](#resume-after-a-power-cut). Replaces all the options above. |
| `-n N` | off | Run N devices in parallel |

Each device and benchmark pair goes through four steps. If a step fails, the later steps are
skipped, **except cleanup, which always runs**. Benchmarks that don't support a host's OS are
skipped with a reason.

| Step | On the worker |
|---|---|
| `test_init` | Fetch the benchmark: copy it from the controller, git clone, download, or copy from a network share |
| `test_setup` | Install the suite unless it's already installed, record it in `benchlab/registry.json`, then run sysprep (`sysprep.sh` / `sysprep.ps1`), which reboots once. Wait for the new boot. |
| `test_execute` | N passes with a cooldown between them. Copy **every log back**, even if a pass failed, then parse and write the CSV. |
| `test_cleanup` | Delete the run logs. Uninstall the suite **only if** the next benchmark on that device uses a different suite (e.g. 3DMark stays installed between Fire Strike and Night Raid). |

#### SpacePixel

[SpacePixel](https://github.com/Bharath-5/spacepixel) measures and checks GPUs and their drivers with four APIs. benchlab
downloads its release once on the controller, checks the checksum and copies it to the workers, which need no internet
access for it.

| Benchmark | Workers | Result |
|---|---|---|
| `spacepixel-vulkan`, `spacepixel-opencl` | Linux, Windows | Speed of fill rate, triangles, compute, copies, shader compilation and more; under a minute per pass |
| `spacepixel-d3d11`, `spacepixel-d3d12` | Windows | The same with Direct3D |
| `spacepixel-check` | Linux, Windows | Are the drivers correct? Counts passed tests, known driver faults and new failures of every GPU and API. A new failure fails the run. |

```bash
pytest -v --hosts all --benchmarks spacepixel-vulkan,spacepixel-opencl -n 4
pytest -v --hosts win1 --benchmarks spacepixel-check --runs 1
```

- **Workers:** Windows x64, x86 or arm64, or Linux x64 with glibc 2.38 or newer (Ubuntu 24.04, Debian 13). There is no Linux build
  for Arm, so it doesn't run on a Raspberry Pi. The GPU's Vulkan or OpenCL driver must be installed.
- **Reports:** each pass brings SpacePixel's own `report.html` home, in `run_logs/runN/out/`. After a failure, open that first.
- **Two GPUs:** the speed benchmarks take the dedicated GPU. `controller.log` says which one was measured. To choose, add an entry with
  `options: {mode: bench, api: vulkan, device: intel}` to `inventory/benchmarks.yaml`.
- **Known problem:** on Intel HD Graphics 530 with Mesa 26.3.3, `spacepixel-check` sometimes fails in `shader_clock` (57 of 221 tries). The
  GPU's clock restarts while the shader runs. SpacePixel 1.0.1 doesn't list this as a known fault yet.
- **No GPU driver:** a run that finds only a software renderer fails, so that a CPU's speed is never listed as a GPU's.

#### Resume after a power cut

If the controller or a worker loses power, or you stop a run, the session folder keeps every
result that was finished. Finish the rest with:

```bash
pytest -v --resume results/20261217-143331 -n 3      # -n = number of devices in that session
```

benchlab reads the session's plan and settings from its `session.yaml`, and works into the
same folder:

| A benchmark that… | On resume |
|---|---|
| has a result and was cleaned up | is skipped |
| has a result, but its cleanup didn't run | only runs cleanup |
| has no result (not started, interrupted or failed) | runs again from the start |

`summary.csv` is then rebuilt from everything in the folder. In the GUI, an interrupted last
session shows a banner with a **Resume** button, and every session in **History** that is
missing results has one too.

#### From the browser (GUI)

```bash
benchlab-gui                  # opens http://127.0.0.1:8765/?token=... in your browser
benchlab-gui --port 8780      # if 8765 is taken
benchlab-gui --no-browser     # print the link instead of opening it
```

The GUI does everything the text mode does, on the same engine. The page has three areas:
the **sidebar** (Network, Inventory, Benchmarks), the **board** (one lane per machine) and the
**Activity** log at the bottom.

**Step 1: add machines.** Type a subnet and press **Scan**. Found machines are listed with
their OS. Grey ones are already in your inventory. Drag a new one into **Inventory**, or hover
it and press **+**, and fill in the form. The password is used once to install benchlab's SSH
key and is never stored. **+ By IP** adds a machine the scan didn't find.

<p align="center"><img src="docs/screenshots/onboard.png" width="480" alt="The Add machine form: IP address, name, operating system, username, password, run mode and the passwordless sudo option"></p>

In Inventory, a green dot means the machine answers on SSH and a red dot means it's offline.

**Step 2: plan the run.** Drag machines from Inventory onto the board (or double-click
them, or use **Add all online hosts**). Each machine gets a lane. Then drag benchmarks from
the sidebar onto the lanes. They run top to bottom, so drag within a lane to reorder, or onto
another lane to move. **+all** on a benchmark adds it to every lane that can run it. A lane
refuses (and shakes for) a benchmark its OS can't run. The coloured dots on a benchmark show
which OSes it supports: yellow Linux, blue Windows. Set **Runs** and **Cooldown** in the
toolbar. The board is saved in your browser, so it's still there next time.

**Step 3: run.** Press **Trigger**, check the summary, confirm. Every lane runs at the same
time, each on its own machine. You can follow:

- the **overall bar** at the top, with the elapsed time;
- for each lane: its progress bar, the current step and run (`execute: run 2/3`), and a
  status for each benchmark, with four small bars for init, setup, execute and cleanup;
- the **Activity** log, which you can filter to one machine.

![A run in progress: two lanes running, one finished with a failure, and the live activity log](docs/screenshots/running.png)

**Stop** ends the run on every machine. Cleanup doesn't run after a Stop, so a suite can stay
installed. The next run reuses or replaces it.

**Step 4: results.** When every lane has finished, a panel shows the session folder (with a
**Copy path** button), the reason for each failure, and the summary table: the average of
every metric, one column per machine. **New run** clears it for the next one.

![Results: the session folder, the reason for a failure, and the cross-machine summary table](docs/screenshots/results.png)

**Step 5: history.** The **History** tab lists every session in `results/`, newest first, with
its status: *Complete*, *Missing results* (something failed), *Interrupted* (power cut or
crash) or *Stopped*. Open one to see:

- every metric's average per machine, with a bar showing how it compares with the other
  machines in that row;
- how much the runs varied (`±CV%`). Over 3 % is marked ⚠ *noisy*: give it more runs or a
  longer cooldown. Hover a value for all its runs, min, max and standard deviation;
- the **devices** it ran on (model, OS, kernel, CPU, GPU, driver, RAM);
- **Download summary.csv** and every machine's own CSV, and **Resume** if results are missing.

![History: one session's results with in-cell bars and run-to-run variation, and the devices it ran on](docs/screenshots/history.png)

**Compare with…** picks an earlier session. For every benchmark that ran on the same machine
in both, you see before, now and the change: ▲ better, ▼ worse, or ≈ when the change is
smaller than the runs' own variation (noise). Higher is better, except for metrics named like
times (`time`, `ms`, `latency`), where lower is better.

![Comparing two sessions: change per machine and metric, better and worse first](docs/screenshots/compare.png)

**Themes.** *Black coffee* is the default. The picker in the top bar switches to another
theme, and your browser remembers the choice.

| Black coffee (default) | Midnight | Pure black |
|---|---|---|
| ![](docs/screenshots/themes/coffee.png) | ![](docs/screenshots/themes/midnight.png) | ![](docs/screenshots/themes/black.png) |
| **Espresso** | **Graphite** | **Light** |
| ![](docs/screenshots/themes/espresso.png) | ![](docs/screenshots/themes/graphite.png) | ![](docs/screenshots/themes/light.png) |

Under the hood, Trigger runs `pytest --plan <file> -n <lanes>`, so results are identical to the
text mode. The server listens on 127.0.0.1 only and needs no extra packages. The link it opens
carries a key that changes each time the GUI starts, so other users and programs on the same
computer can't drive it: open the page with the printed link, not by typing the address. If you
close it, a run in progress carries on and still writes its results.

### 6. Results

Every run creates one session folder, and **each device gets its own folder**:

```
results/20261216-174527/
├── session.yaml                   what was asked: plan, runs, cooldown; status (for --resume)
├── summary.csv                    all devices side by side (Avg per device), device rows first
└── rpi/
    ├── controller.log             every command run on this device + its output
    ├── sysinfo.txt                OS, CPU, RAM, GPU/driver, displays (full detail)
    ├── device.json                the short version: Model, OS, Kernel, CPU, GPU, Driver, RAM
    ├── rpi_glmark2.csv            Metric, Run1…RunN, Avg, Min, Max, StdDev, CV%
    └── glmark2/
        ├── run_logs/run1/         stdout.log + any file the benchmark wrote
        ├── artifacts/             suite files written elsewhere (e.g. 3DMark's Documents folder)
        └── system/                OS logs for the run (Linux: journal, kernel; Windows: System, Application)
```

```csv
Metric,Run1,Run2,Run3,Avg,Min,Max,StdDev,CV%
glmark2 Score,254.0,254.0,253.0,253.667,253.0,254.0,0.577,0.23
build use-vbo=false FPS,346.0,353.0,353.0,350.667,346.0,353.0,4.041,1.15
```

`StdDev` is the sample standard deviation of the runs, and `CV%` is `StdDev / Avg` in percent:
how much the runs disagree. Below about 1 % is very stable. A metric over 3 % is reported as
*noisy* in `controller.log` and the GUI: the result is less trustworthy, so add runs or
lengthen the cooldown. Both need at least 2 runs.

`summary.csv` starts with one `device` row per fact, so every column says what it was
measured on. If a benchmark says which GPU it used, a `GPU used by …` row names it, because a laptop often has two:

```csv
Benchmark,Metric,rpi,nuc
device,Model,Raspberry Pi Zero 2 W Rev 1.0,Intel NUC8i5BEH
device,GPU,vc4-drm v3d,Intel UHD Graphics 620
glmark2,glmark2 Score,253.667,1890.0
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

`selftest-a,selftest-b` and `hello-bench` also work on real Linux and Windows workers, as a
quick check of everything except the GPU. The GUI works with fake workers too: start it with the
same `BENCHLAB_INVENTORY` and `BENCHLAB_RESULTS`.

### 8. Adding benchmarks

| You have… | You write | Guide |
|---|---|---|
| A benchmark in a folder on the controller (a portable build, an installer, a script) | The GUI's **+ New** form, or one entry in `inventory/benchmarks.yaml`. No Python. | [Route A](#route-a-a-benchmark-from-a-folder-on-the-controller-no-python) |
| Another preset of a benchmark benchlab already knows | One entry in `catalogue.yaml` | [Route B](#route-b-a-new-variant-of-an-existing-suite) |
| Something that needs logic: build from source, a package manager, special result files | One Python file | [Route C](#route-c-a-new-suite-in-python) |

All three are in [Onboarding a new benchmark](#onboarding-a-new-benchmark), at the top of the
developer guide.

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
| `--resume …: no session.yaml` | Only sessions started by this version of benchlab can be resumed. Older ones show in History but without Resume. |
| A metric is marked *noisy* | Its runs differ by more than 3 %. Close other programs on the worker, add `--runs`, or lengthen `--cooldown` so it cools down between passes. |
| SpacePixel: `GLIBC_2.38 not found` | The Linux worker is too old for the released build. It needs Ubuntu 24.04, Debian 13 or newer. |
| SpacePixel "found no GPU … measured the CPU instead" | Install the GPU's Vulkan or OpenCL driver on the worker, or name the device in the benchmark's options. |
| `benchmark source not found on the controller` | The `source:` of a `custom` benchmark is wrong. Relative paths start at the benchlab folder. `~` works. |
| A `custom` benchmark is copied every time | Something in its folder changes on every run (e.g. a log file the benchmark writes next to itself). Make it write to its run folder (its working directory) instead. |
| Windows: copying a big benchmark is very slow, and the log says "SFTP upload … failed" | Benchmark folders are sent over SFTP. Check that `C:\ProgramData\ssh\sshd_config` still has `Subsystem sftp sftp-server.exe`, then `Restart-Service sshd`. |
| GUI: port already in use | Another `benchlab-gui` is running, or use `--port 8780`. |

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
    G["benchlab-gui<br/>browser page"] -. "plan.yaml" .-> PY
    PY -. "events.jsonl" .-> G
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
| Events (`events.py`) | Progress as JSON lines, for front-ends | New event kinds |
| GUI (`gui/`) | Scan, onboard, schedule and run from a browser; reads events | — |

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
- Each case knows the next benchmark on **its own** host (`Case.next_bench`), which is what
  lets `--plan` give every host a different list without breaking the uninstall look-ahead.
- With `BENCHLAB_EVENTS=<file>`, every process appends progress events (session, step
  start/end, log lines with run i/N, done) to one JSON-lines file, one `O_APPEND` write per
  line. The GUI polls this file. Without the variable, nothing is written.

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
If the machine isn't back within a minute, look it up by MAC every 30 s: read the controller's ARP
table, sweep the old IP's /24 (or `extra.subnet`) to refresh it, and keep only candidates that
answer on the SSH port, preferring a new IP over a stale entry for the old one. A machine that
answers on the old IP but with a different MAC is not accepted.

**Copying benchmarks from the controller** (`Worker.put_dir`, used by the `custom` suite). The
source folder is packed into one `.tar.gz` on the controller (whole-second mtimes, no owner
names), sent in one transfer and unpacked on the worker with `tar` (Linux) or the `tar.exe`
built into Windows 10+. A fingerprint of the source (every file's relative path, size and
mtime) is stored next to the copy as `.benchlab-source`. If it matches, nothing is sent, so
consecutive cases and later sessions reuse the copy. If it differs, the copy is replaced and
the install marker is deleted, which forces a reinstall. The fingerprint doesn't read file
contents, so it stays instant even for multi-GB installers.

**Resume.** At the start of a session the controller writes `session.yaml`: the per-host
plan, runs, cooldown, order and skip-reboot, plus `status: running`. At the end it records
`complete`, `incomplete` (a planned benchmark has no CSV) or `stopped`. A session still
marked `running` with no process behind it was interrupted. `--resume` rebuilds the cases
from that plan. A case's CSV means "measured", and `<host>/<bench>/.complete`, written at the
end of cleanup, means "cleaned up". From those two, each case is skipped, cleanup-only, or run
again. Skips carry the message `resume: …`, which the GUI shows as done rather than skipped.

**Statistics.** `results.stats()` computes Avg, Min, Max, sample StdDev and CV% for every
metric. `--runs 1` leaves the spread columns blank. The noise limit (`NOISY_CV`, 3 %) is a
constant in `results.py`. The GUI's compare view treats a change smaller than the larger CV%
of the two sessions as noise.

**Device details.** `Worker.facts()` runs one short script (bash: `/proc`, `lscpu`, `lspci`,
`/sys/class/drm`, `glxinfo` or the Mesa package; PowerShell: CIM classes) and keeps its
`key=value` lines. A probe that is missing on a minimal system just leaves that fact out.

**Your catalogue.** `benchmarks.catalogue()` merges the built-in `catalogue.yaml` with
`inventory/benchmarks.yaml` (`BENCHLAB_LOCAL_CATALOGUE` overrides the path). The GUI form
calls `save_local()`/`delete_local()`, which validate the entry by building it before writing,
and replace the file atomically.

**Log collection** runs in a `finally:` block, so failed runs bring their logs home too. Each run
folder is tarred on the worker, copied in one transfer, and unpacked with `tarfile`'s
`filter="data"` (no `..` or absolute paths). Collection problems are logged, never raised.

**Windows specifics** (`remote/windows.py`):
- Every command is a PowerShell script sent with `-EncodedCommand`: no quoting problems, and it
  doesn't matter which default shell sshd uses. Scripts stick to Windows PowerShell 5.1 syntax.
- Small files travel as base64 inside commands, in chunks that stay under cmd.exe's
  8191-character limit. Files of 64 KB or more (benchmark packages) go over SFTP, which Windows
  OpenSSH enables by default, as `/C:/path`. If SFTP fails they fall back to base64 chunks.
  Run folders are packed with the `tar.exe` built into Windows 10+.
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
| Whole pipeline, serial and `-n 2`, failure path, per-host plans + events, a `custom` benchmark | `tests/integration/` | nothing |
| `custom` suite: copy, skip-if-unchanged, install, run, uninstall, bad catalogue entries | `tests/unit/test_custom.py` | nothing |
| GUI server: API, guards, parallel run, Stop, history, downloads, resume, the benchmark form | `tests/integration/test_gui.py` | nothing |
| Resume after an interruption, statistics columns, device rows | `tests/integration/test_pipeline.py`, `tests/unit/test_results.py` | nothing |
| Windows worker on real Windows (console mode), incl. `hello-bench`, an SFTP upload, device details and resume | CI job `windows-e2e` | GitHub Actions |
| Real devices | `tests/test_benchmarks.py --hosts …` | workers |

### Roadmap / known limits

- Run Windows on real hardware: reboot, desktop mode, WinSAT, and onboarding with a password
- Pin SSH host keys at onboarding; a narrower sudoers rule
- `wayland` display mode for glmark2
- Live progress in the text mode for `-n` runs (xdist hides `-s` output; the GUI and
  `controller.log` have it)
- Run vkmark on a device with a Vulkan driver (e.g. a Raspberry Pi 4/5) and add its real log as
  the parse-test sample
- Unigine Heaven / Superposition: their command-line automation needs the paid Pro edition, so
  there's no built-in suite. With a Pro licence, add one as a Route A benchmark.
- 3DMark: needs a Professional licence for command-line use (sketch in `catalogue.yaml`)

---

## Part 3 — Developer guide

### Onboarding a new benchmark

benchlab separates two things:

- a **suite** is what gets installed: a Python class in `benchlab/benchmarks/`;
- a **benchmark** is one named workload of a suite: an entry in `catalogue.yaml`.

3DMark is one suite, and Fire Strike and Night Raid are two benchmarks of it. Consecutive
benchmarks of the same suite share one install.

Pick a route:

- **Route A:** the benchmark is in a folder on the controller (or your "main host"). No Python.
- **Route B:** it's another preset of a benchmark benchlab already has. One YAML entry.
- **Route C:** it needs real logic (building from source, packages, odd result files). One Python file.

#### Route A: a benchmark from a folder on the controller (no Python)

Use this when you already have the benchmark: a portable build, an installer (`.exe`, `.msi`,
`.deb`), a zip you unpacked, or a script. benchlab copies the folder to each worker, installs
it once, runs it for every pass and parses what it prints. It works on Linux and Windows.

```mermaid
flowchart LR
  F["~/benchmarks/mybench/<br/>on the controller"] -- "init: copy<br/>(skipped if unchanged)" --> S["src/mybench/<br/>on the worker"]
  S -- "setup: install command<br/>(once)" --> P["suites/mybench/"]
  P -- "execute: run command<br/>(every pass)" --> R["runs/…/runN/stdout.log"]
  R -- "parsed with your rules" --> CSV["CSV"]
```

`examples/hello-bench/` is a complete, working example (it times a loop, no GPU needed).
Copy it as a starting point.

**A1. Put the benchmark in a folder on the controller.** Anywhere: your home folder, a USB
disk, a network mount. Add small install scripts next to it if installing takes more than
one line.

```
~/benchmarks/mybench/
├── mybench.exe            (or a Linux binary, an installer, a script…)
├── install.ps1            optional: how to install it on Windows
└── install.sh             optional: how to install it on Linux
```

**A2. Run it by hand once** on one worker, and save its output. You need the output to write
the parse rule in A4.

**A3. Describe it.** Either use the form in the GUI (**Benchmarks → + New**), or add an entry
to `inventory/benchmarks.yaml` by hand. That file is *your* catalogue: it's gitignored, so a
`git pull` never conflicts with it, and it's merged with the built-in
`benchlab/benchmarks/catalogue.yaml` (a name may be in only one of the two). The form writes
the same file.

<p align="center"><img src="docs/screenshots/bench-form.png" width="560" alt="The New benchmark form: name, folder, Linux and Windows commands, the rule that reads the score, and a test against saved output"></p>

The form checks the folder exists, and **Test** tries your rules on output you paste. Your own
benchmarks have a dashed border and a ✎ button to edit or delete them. By hand, the entry
looks like this:

```yaml
  - name: mybench                         # what you pick in the GUI / pass to --benchmarks
    suite: custom                         # always "custom" for this route
    options:
      source: ~/benchmarks/mybench        # folder or single file on the controller
      linux:                              # leave out an OS you don't need
        install: sh install.sh            # optional; runs once, inside the copied folder
        run: '"$BENCH_PREFIX/mybench" --quick'
      windows:
        install: '& .\install.ps1'
        run: '& "$env:BENCH_PREFIX\mybench.exe" --quick'
      parser:
        regex:
          - {pattern: 'Score:\s*(?P<score>[\d.]+)', metrics: {Score: score}}
```

That's all. `mybench` now appears in the GUI's benchmark list and works with `--benchmarks`.
Entries you put in `benchlab/benchmarks/catalogue.yaml` instead work the same way, but that
file belongs to the project (fine if you plan to contribute the benchmark).

**A4. How the commands run.** Linux commands are **bash**, Windows commands are **PowerShell 5.1**.

| Command | When | Working folder | Fails the case when |
|---|---|---|---|
| `install` (optional) | setup, only if not installed yet | the copied folder | it exits non-zero |
| `run` | execute, once per pass | the pass's own run folder | it exits non-zero, or the parser finds no metric |
| `uninstall` (optional) | cleanup, if the next benchmark is a different package | the copied folder | never (a warning is logged) |

Every command gets these environment variables:

| Variable | Linux | Windows | Meaning |
|---|---|---|---|
| `BENCH_SRC` | `$BENCH_SRC` | `$env:BENCH_SRC` | The copy of your `source` folder on the worker |
| `BENCH_PREFIX` | `$BENCH_PREFIX` | `$env:BENCH_PREFIX` | An empty folder to install into. benchlab deletes it at cleanup. |
| `BENCH_RUN_DIR` | `$BENCH_RUN_DIR` | `$env:BENCH_RUN_DIR` | The current pass's folder. Files the benchmark writes here come back to the controller. |

Without an `install` command, benchlab just copies the folder, and `run` can use
`$BENCH_SRC` directly. Cleanup always deletes both folders, after `uninstall` if you gave one.

**A5. Parse rules.** Each pass's output must give at least one number, or the pass fails.

| Output | `parser:` |
|---|---|
| Text, e.g. `Score: 1234` | `regex: [{pattern: 'Score:\s*(?P<v>[\d.]+)', metrics: {Score: v}}]` |
| Text, one line per test, e.g. `Test fog: 61.5 fps` | `regex: [{pattern: 'Test (?P<t>\w+): (?P<fps>[\d.]+) fps', metrics: {"{t} FPS": fps}}]` (one metric per matching line) |
| A JSON file | `json: {FPS: results.0.fps}` plus `result_file: result.json` |
| An XML file | `xml: {Score: results/result/score}` plus `result_file: result.xml` |

`pattern` is a Python regular expression and `^` matches at the start of any line. In
`metrics`, the key is the CSV row name (it can use `{group}` placeholders) and the value is the
group that holds the number. Several rules, and several kinds, can be combined. Test your
pattern against the output you saved in A2, e.g. at [regex101.com](https://regex101.com)
with the *Python* flavour.

**A6. Recipes.**

| Situation | `install` | `run` |
|---|---|---|
| Windows portable `.exe` | *(none)* | `& "$env:BENCH_SRC\bench.exe" -quiet` |
| Windows GUI program | *(none)* | `Start-Process -Wait "$env:BENCH_SRC\bench.exe" -ArgumentList '-auto'` (`&` doesn't wait for GUI programs) |
| Windows `.msi` | `Start-Process -Wait msiexec -ArgumentList '/i', 'bench.msi', '/qn', "INSTALLDIR=$env:BENCH_PREFIX"` | `& "$env:BENCH_PREFIX\bench.exe"` |
| Windows setup `.exe` (NSIS) | `Start-Process -Wait .\setup.exe -ArgumentList '/S', "/D=$env:BENCH_PREFIX"` | `& "$env:BENCH_PREFIX\bench.exe"` |
| Linux binary or script | *(none)* | `"$BENCH_SRC/bench" --quick` (keep its execute bit, or use `sh "$BENCH_SRC/bench.sh"`) |
| Linux `.tar.gz` | `tar -xzf bench.tar.gz -C "$BENCH_PREFIX"` | `"$BENCH_PREFIX/bench/bin/bench"` |
| Linux `.deb` | `sudo -n apt-get install -y ./bench.deb` (and `uninstall: sudo -n apt-get remove -y bench`) | `bench --quick` |
| A GPU benchmark on Linux, desktop mode | *(any)* | `DISPLAY=:0 "$BENCH_SRC/bench"` |

`sudo -n` works because onboarding sets up passwordless sudo. Windows SSH sessions of
administrators are already elevated. GUI and DirectX benchmarks on Windows need run mode
`desktop` (autologon) on the machine.

**More options** (all optional):

| Option | Default | Meaning |
|---|---|---|
| `package` | the benchmark's `name` | Entries with the same `package` share one copy and one install, like two presets of one suite. Give them the same `source` and `install`. |
| `result_file` | `stdout.log` | The file in the run folder that `parser` reads |
| `run_timeout` | `1800` | Seconds before one pass is killed |
| `install_timeout` | `3600` | Seconds allowed for `install` and `uninstall` |

Two presets of one package, installed once:

```yaml
  - name: mybench-low
    suite: custom
    options: &mybench
      package: mybench
      source: ~/benchmarks/mybench
      windows: {install: '& .\install.ps1', run: '& "$env:BENCH_PREFIX\mybench.exe" -preset low'}
      parser: {regex: [{pattern: 'Score:\s*(?P<v>[\d.]+)', metrics: {Score: v}}]}
  - name: mybench-high
    suite: custom
    options:
      <<: *mybench
      windows: {install: '& .\install.ps1', run: '& "$env:BENCH_PREFIX\mybench.exe" -preset high'}
```

**How the copy works.** At init, benchlab packs the folder into one `.tar.gz`, sends it in one
transfer (SFTP on Windows) and unpacks it on the worker. It remembers a fingerprint of the
folder (every file's name, size and modification time). When the next case or the next
session finds the same fingerprint, nothing is sent. When you change a file, the copy is
replaced and the benchmark installed again. Very large installers (many GB) also work, but if
every worker can reach a file server, copying from a network share may be faster (Route C, see
the commented examples in `glmark2.py` and `winsat.py`).

**A7. Try it:**

```bash
pytest -v -s --hosts <name> --benchmarks mybench --runs 1 --skip-reboot   # quick check
```

or put it on a lane in the GUI with **Skip reboot** ticked. If a pass fails, read
`results/<session>/<host>/mybench/run_logs/run1/stdout.log`, then `controller.log`, which shows
every command benchlab sent.

#### Route B: a new variant of an existing suite

If the suite already exists and you only want other options (other scenes, another preset),
add a catalogue entry and you're done:

```yaml
# benchlab/benchmarks/catalogue.yaml
  - name: glmark2-terrain        # what you pass to --benchmarks; must be unique
    suite: glmark2               # an existing suite
    options: {scenes: [terrain]} # keyword arguments for the suite class's __init__
```

#### Route C: a new suite in Python

##### Step 1: Write the suite class

Create `benchlab/benchmarks/<suite>.py`. Every module in that folder is imported
automatically, so you don't need to register it anywhere else. Copy the closest example:
`winsat.py` (Windows, built in, ~60 lines) or `glmark2.py` (Linux, built from source).

```python
from benchlab.benchmarks import register_suite
from benchlab.benchmarks.base import Benchmark
from benchlab.parsers import RegexParser, Rule
from benchlab.remote import Worker


@register_suite("mybench")
class MyBench(Benchmark):
    parser = RegexParser([Rule(r"Score:\s*(?P<s>\d+)", {"Score": "s"})])
    os_support = ("windows",)          # or ("linux",) or both
    run_timeout = 1800                 # seconds, for one pass

    def __init__(self, name: str, preset: str = "default"):
        super().__init__(name, preset=preset)  # catalogue `options` arrive here
        self.preset = preset

    def init(self, w: Worker) -> None: ...
    def install(self, w: Worker) -> None: ...
    def is_installed(self, w: Worker) -> bool: ...
    def run_command(self, w: Worker) -> str: ...
    def uninstall(self, w: Worker) -> None: ...
```

When each method is called:

| Method | Called in | Must |
|---|---|---|
| `init` | init step, every case | Fetch the sources or installer onto the worker (git clone or network share). Safe to repeat. |
| `is_installed` | setup, before and after `install` | Return quickly and have no side effects. |
| `install` | setup, only if `is_installed()` is False | Install into `self.suite_dir(w)`. Safe to run again after a failed attempt. |
| `run_command` | execute, once per pass | Return one command: bash on Linux, PowerShell on Windows. It runs with cwd = that pass's run dir, and its stdout/stderr go to `stdout.log`. A non-zero exit fails the run. |
| `uninstall` | cleanup, only when the next benchmark uses another suite | Remove the install, sources **and** partial installs, then call `self.unregister(w)`. |
| `version` (optional) | after install | Return a version string, stored in the worker's registry. |
| `artifact_paths` (optional) | after execute | List files the benchmark writes outside the run dir (e.g. 3DMark's Documents folder), so they are copied back too. |

Things to watch out for:

- Run everything through `w.run()` / `w.sudo()` / `w.exists()` / `w.remove()`, never
  `subprocess`. That keeps it OS-neutral and logged.
- Quote every path and option: `shlex.quote` for bash, `ps_quote` for PowerShell. Validate
  options that end up in a command (see the `isalnum()` check in `WinSAT.__init__`).
- On Windows, `& 'app.exe'` waits for console programs but **not** for GUI programs. Use
  `Start-Process -Wait` for those.
- GUI benchmarks need a display: `display: desktop` on Windows, `x11` on Linux. Use
  `w.host.display` to pick the right binary or flags (see `Glmark2.run_command`).
- Installers on a network share: see the commented examples in `Glmark2.init`
  (Linux: CIFS/NFS) and `WinSAT.init` (Windows: `net use` + `Copy-Item`).

##### Step 2: Choose a parser

Each pass produces one metrics dict, read from `result_file` in the run dir (`stdout.log` by
default). Its keys become the CSV rows.

| Benchmark output | Parser |
|---|---|
| Text | `RegexParser([Rule(pattern, {"name {group}": "value_group"})])` |
| JSON file | `JsonParser({"FPS": "results.0.fps"})`, plus `result_file = "result.json"` |
| XML file | `XmlParser({"Score": "results/result/graphicsScore"})`, plus `result_file` (e.g. 3DMark `--export`) |

If a pass's parser returns no metrics, the run fails, so make your patterns match the real
output exactly. `MultiParser` combines several parsers.

##### Step 3: Add catalogue entries

Add at least one entry with `suite: mybench` to `benchlab/benchmarks/catalogue.yaml`
(the format is shown in Route B). `tests/unit/test_catalogue.py` checks that every entry
loads.

##### Step 4: Add a real sample log and a parse test

Run the benchmark by hand once on a real machine and save its output to
`tests/unit/samples/mybench_<device>.log`. Then add `tests/unit/test_mybench.py`:

```python
from pathlib import Path
from benchlab.benchmarks.mybench import MyBench

SAMPLES = Path(__file__).parent / "samples"

def test_parse_real_log():
    m = MyBench("mybench").parse((SAMPLES / "mybench_<device>.log").read_text())
    assert m["Score"] == 1234          # a value you read from the log yourself

def test_parse_error_output():
    assert MyBench("mybench").parse("Error: no GPU\n") == {}
```

##### Step 5: Try it

```bash
pytest                                                    # offline: must stay green
benchlab-reparse results/<dir>                            # re-parse saved logs after a parser fix
pytest -v -s --hosts <name> --benchmarks mybench --runs 1 --skip-reboot   # quick, on a real worker
pytest -v -s --hosts <name> --benchmarks mybench --runs 3                 # the full cycle
```

The quick run checks init, install, one pass, parsing and cleanup without waiting for a
reboot. The full run adds the sysprep reboot and the averaging.

**Checklist:** suite file · `os_support` set · catalogue entry · real sample log · parse
test · one real run on each OS in `os_support` · the `License` section below updated with
the benchmark's own license.

### Code map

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
│   ├── results.py         CSVs with statistics, summary, session.yaml (resume)
│   ├── net.py             port_open(), ARP / find a host by MAC
│   ├── events.py          progress as JSON lines (for the GUI)
│   ├── gui/               benchlab-gui: server.py (stdlib HTTP) + static/ (HTML, CSS, JS)
│   ├── remote/            base (interface), linux, windows, local (fake), onboarding
│   └── benchmarks/        base, catalogue.yaml, custom (folder on the controller), glmark2, vkmark, spacepixel, winsat, selftest
├── tests/
│   ├── conftest.py        pytest glue (read its docstring first)
│   ├── test_benchmarks.py the four steps, run against real machines
│   ├── unit/              pure-logic tests + samples/ (real logs)
│   └── integration/       whole pipeline against fake local hosts
├── examples/hello-bench/   the smallest `custom` benchmark: copy it to start your own
├── docs/screenshots/      README pictures + make_screenshots.py (regenerates them)
└── scripts/               sysprep.sh, sysprep.ps1 (run on the worker, reboot it)
```

| I want to… | Change |
|---|---|
| Add a benchmark I have in a folder | the GUI's **+ New** form, or `inventory/benchmarks.yaml` (`suite: custom`) |
| Add a variant of a benchmark | `benchlab/benchmarks/catalogue.yaml` |
| Add a benchmark suite | `benchlab/benchmarks/<suite>.py` + catalogue + sample log + parse test |
| Support another OS | `benchlab/remote/<os>.py` (a `Worker`), plus a branch in `get_worker()` |
| Change what a step does | `tests/test_benchmarks.py` |
| Change selection or ordering | `benchlab/planning.py` |
| Change the GUI | `benchlab/gui/static/` (page), `benchlab/gui/server.py` (API) |
| Add or change a colour theme | the `themes` block at the top of `benchlab/gui/static/style.css`, plus an `<option>` in `index.html` |
| Refresh the README screenshots | `python docs/screenshots/make_screenshots.py --themes` (needs `pip install playwright && playwright install chromium`) |
| Report more progress | `events.emit(...)` in `tests/conftest.py`, handled in `applyEvent()` in `app.js` |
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
onto the workers at run time, and each keeps its own license: glmark2 is GPL-3.0, vkmark is LGPL-2.1, SpacePixel is MIT, WinSAT is part
of Windows, and 3DMark needs its own (Professional) license for command-line use.
