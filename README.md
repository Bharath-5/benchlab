# benchlab

benchlab runs graphics benchmarks on many machines from one controller PC.
**pytest** runs on the controller and drives each worker machine over **SSH**.
On every worker, each benchmark is fetched, installed and run 3 times, with a reboot first.
The logs come back to the controller and are turned into one CSV per device and benchmark, plus a summary that compares all devices.

| Status | |
|---|---|
| Linux workers (desktop X11, headless DRM) | ✅ verified on hardware (Raspberry Pi Zero 2 W) |
| Parallel execution across devices | ✅ verified with the integration suite (local fake hosts) |
| Windows 10/11 workers | ⏳ phase 2. The interfaces are in place (see [Windows plan](#windows-plan-phase-2)) |

---

## Part 1 — Usage

### 1. Requirements

| Machine | Needs |
|---|---|
| Controller | Linux, Python ≥ 3.11, `ssh-keygen`, on the same network as the workers |
| Linux worker | `sshd` running; a user with sudo rights; a GPU driver. **Desktop (`x11`)**: the benchmark user auto-logs in to a desktop on `:0`. **Headless (`drm`)**: the user is in the `video` and `render` groups, and a display output is connected or forced on (see [Troubleshooting](#9-troubleshooting)) |

### 2. Install (controller)

```bash
cd benchlab
python3 -m venv .venv
.venv/bin/pip install -e .
source .venv/bin/activate          # do this in every new terminal
pytest                             # offline unit + integration tests, about 5 s
```

### 3. Add workers

```bash
python -m benchlab.discover                          # scans your /24
python -m benchlab.discover --subnet 10.0.5.0/24     # or a specific subnet
python -m benchlab.discover --scan-only              # just list machines
```

For each machine found, choose **`a`**dd, **`s`**kip or **`q`**uit. When you add one, it asks for:

| Prompt | Answer |
|---|---|
| OS | `linux` (Windows is phase 2) |
| Username / Password | A login on the worker. The password is used **once** to install the controller's SSH key and is never stored. |
| Display mode | `drm`: headless or console, renders straight to the GPU. `x11`: auto-logged-in X11 desktop. |
| Passwordless sudo | `y`. It's needed for reboots and package installs. |
| Name for this worker | Defaults to the machine's own `hostname`. |

The machine is saved to `inventory/hosts.yaml`. That file is gitignored and contains no secrets. See `inventory/hosts.example.yaml` for the format.

### 4. Run benchmarks

```bash
# one device, one benchmark
pytest -v -s --hosts rpi --benchmarks glmark2

# several devices in parallel (one process per device)
pytest -v --hosts all --benchmarks glmark2,glmark2-shading -n 4

# many benchmarks, grouped so each suite is installed once per device
pytest -v --hosts all --benchmarks glmark2,selftest-a,glmark2-shading --order suite -n auto
```

| Option | Default | Meaning |
|---|---|---|
| `--hosts` | (required) | `all`, or a comma list of names from `inventory/hosts.yaml` |
| `--benchmarks` | `glmark2` | Comma list from `benchlab/benchmarks/catalogue.yaml`. Runs in this order. |
| `--order` | `given` | `suite`: group benchmarks of the same suite together, so each suite is installed only once |
| `--runs` | `3` | Passes per benchmark (columns Run1…RunN) |
| `--cooldown` | `60` | Seconds to wait between passes |
| `--skip-reboot` | off | Debug option: skip the sysprep reboot |
| `-n N` | off | Run N devices in parallel. Use the number of devices, or `auto`. |

Each device and benchmark pair goes through four steps. If a step fails, the steps after it are skipped, except **cleanup, which always runs**.

| Step | What happens on the worker |
|---|---|
| `test_init` | Fetch the benchmark with `git clone`. The commented-out example in `Glmark2.init` shows how to copy from a CIFS/NFS share instead. |
| `test_setup` | Install the suite, unless the previous benchmark already left it installed. Record it in `~/benchlab/registry.json`. Run `scripts/sysprep.sh`, which reboots once, and wait for the worker to come back. |
| `test_execute` | Run N passes with the cooldown between them. **Copy every log back** to the controller (even if a pass failed), then parse them and write the CSV. |
| `test_cleanup` | Delete the run logs on the worker. Uninstall the suite **only if** the next benchmark on that device uses a different suite. |

> Running `pytest` with no `--hosts` runs only the offline tests. Passing `--benchmarks` without `--hosts` is an error that lists your inventory, so you can't silently run nothing.

### 5. Results

Every pytest invocation creates one session folder. **Each device gets its own folder**:

```
results/20261216-174527/
├── summary.csv                       # all devices side by side (Avg per device)
├── rpi/
│   ├── controller.log                # every command run on this device + its output, timestamped
│   ├── sysinfo.txt                   # OS, kernel, CPU, RAM, GPU/driver, display outputs
│   ├── rpi_glmark2.csv               # Metric, Run1, Run2, Run3, Avg
│   └── glmark2/
│       ├── run_logs/
│       │   ├── run1/stdout.log       # console output of pass 1
│       │   ├── run1/…                # any other file the benchmark wrote while running
│       │   ├── run2/…
│       │   └── run3/…
│       ├── artifacts/                # suite files written outside the run dir (e.g. 3DMark Documents)
│       └── system/
│           ├── journal.log           # OS log for the execution window
│           └── kernel.log            # kernel log (GPU resets, OOM kills, throttling…)
└── gpu-box-02/
    └── …
```

`rpi_glmark2.csv` from a real run on a Pi Zero 2 W:

```csv
Metric,Run1,Run2,Run3,Avg
glmark2 Score,254.0,254.0,253.0,253.667
build use-vbo=false FPS,346.0,353.0,353.0,350.667
texture texture-filter=nearest FPS,447.0,451.0,446.0,448.0
…
```

`summary.csv` compares devices. In this example, `gpu-box-02` and its value are made up:

```csv
Benchmark,Metric,rpi,gpu-box-02
glmark2,glmark2 Score,253.667,6811.0
```

### 6. Dry run without hardware

Any inventory entry with `os: local` is a fake worker that runs on the controller, inside its own folder. Combined with the `selftest-*` benchmarks, it exercises the whole pipeline in seconds:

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

### 7. Adding benchmarks

**A new variant of an existing suite** needs only a new entry in `benchlab/benchmarks/catalogue.yaml`, with no code:

```yaml
  - name: glmark2-terrain
    suite: glmark2
    options: {scenes: [terrain]}
```

**A new suite** needs one Python file in `benchlab/benchmarks/`. It's discovered automatically.

```python
from benchlab.benchmarks import register_suite
from benchlab.benchmarks.base import Benchmark
from benchlab.parsers import RegexParser, Rule

@register_suite("unigine-heaven")
class UnigineHeaven(Benchmark):
    parser = RegexParser([Rule(r"FPS:\s*(?P<fps>[\d.]+)", {"FPS": "fps"}),
                          Rule(r"Score:\s*(?P<s>\d+)", {"Score": "s"})])
    os_support = ("linux", "windows")

    def __init__(self, name, preset="extreme"):
        super().__init__(name, preset=preset); self.preset = preset
    def init(self, w): ...           # download / copy installer to the worker
    def install(self, w): ...        # idempotent
    def is_installed(self, w): ...
    def run_command(self, w): ...    # one pass; cwd = that pass's run dir
    def uninstall(self, w): ...
    def artifact_paths(self, w):     # optional: files written outside the run dir
        return []
```

Then add catalogue entries that use `suite: unigine-heaven`, and put a sample log plus a parse test in `tests/unit/`.

Pick a **parser** that matches the benchmark's output (see [Parsing](#parsing)):

| Output | Parser | Example |
|---|---|---|
| Text log | `RegexParser([Rule(pattern, {name_template: group})])` | glmark2 |
| JSON file | `JsonParser({"FPS": "results.0.fps"})`, plus `result_file = "result.json"` | many CLI tools |
| XML file | `XmlParser({"Graphics score": "results/result/graphicsScore"})`, plus `result_file` | 3DMark `--export` |
| Several | `MultiParser([...])` | |

### 8. Fetching from a network share

`Glmark2.init` contains a fully commented-out example for CIFS (and NFS). It mounts the share read-only, copies the files, then unmounts. Copy that pattern into any suite whose installers live on a file server.

### 9. Troubleshooting

| Symptom | Fix |
|---|---|
| `ModuleNotFoundError: rich` | Activate the venv: `source .venv/bin/activate` |
| Only unit tests ran | You forgot `--hosts` |
| `<host> unreachable at …` | The device is off or off the network, or `sshd` is down. Check with `ping` or `ssh`. |
| DRM: "Failed to find a suitable connector" | glmark2-drm needs a connected display output. Plug in an HDMI dummy plug, or force one on: on a Raspberry Pi, append `video=HDMI-A-1:1280x720@60D` to `/boot/firmware/cmdline.txt` and reboot. Check that `cat /sys/class/drm/card*-HDMI*/status` prints `connected`. |
| Build killed / very slow on small boards | Build jobs already scale to RAM (one per GB). A Pi Zero 2 W takes about 30 min. |
| A pass failed | Read `results/<session>/<host>/<bench>/run_logs/runN/stdout.log`, then `system/kernel.log`, then `controller.log` |

---

## Part 2 — Technical design

### Why not Kubernetes

The original idea was Kubernetes. It was rejected for three reasons:
1. **Reboots.** A pod can't cleanly reboot its host. After a reboot, Kubernetes reschedules the pod from scratch, so all test state is lost.
2. **Windows.** Kubernetes Windows nodes must run Windows Server, and Windows containers can't run GUI/DirectX benchmarks.
3. **Measurement noise.** The kubelet and container runtime use RAM and CPU in the background, and GPU access needs device plugins plus display passthrough.

With SSH, the **state lives on the controller**. A worker can reboot freely, and the test just waits for it to come back. The benchmark runs natively, with nothing extra running on the worker apart from `sshd`.

### High-level design

```mermaid
flowchart LR
  subgraph Controller["Controller PC"]
    D["benchlab.discover<br/>scan + onboard"] --> INV[("inventory/hosts.yaml")]
    INV --> PY["pytest + conftest.py<br/>plan, order, incremental steps"]
    CAT[("catalogue.yaml<br/>+ suite classes")] --> PY
    PY --> X{"pytest-xdist<br/>loadgroup scheduler"}
    X -->|"group = host A"| P1["process gw0"]
    X -->|"group = host B"| P2["process gw1"]
    P1 & P2 --> RES[("results/&lt;session&gt;/&lt;host&gt;/")]
    RES --> SUM["summary.csv"]
  end
  P1 -- "SSH (key)" --> WA
  P2 -- "SSH (key)" --> WB
  subgraph WA["Worker A"]
    A1["~/benchlab/<br/>src, suites, runs, registry.json"]
  end
  subgraph WB["Worker B"]
    B1["~/benchlab/…"]
  end
```

**Responsibilities**

| Component | Owns |
|---|---|
| Discovery (`discover.py`) | Finding hosts, one-time key and sudo setup, inventory entries |
| Orchestration (`tests/conftest.py`) | Turning `--hosts × --benchmarks` into ordered *cases*, skip-on-failure, parallel scheduling, the shared session folder, per-host logging, summary |
| Steps (`tests/test_benchmarks.py`) | The four lifecycle steps. They use only the `Worker` and `Benchmark` interfaces, never OS details. |
| Workers (`remote/`) | How to run, copy, reboot and collect logs on one OS |
| Suites (`benchmarks/`) | How to fetch, install, run and parse one benchmark family |
| Parsers (`parsers.py`) | Turning result text into `{metric: value}`. Pure functions. |
| Results (`results.py`, `collect.py`) | Where everything lands on the controller, CSV maths, cross-device summary |

Adding a **device** means only an inventory entry. Adding a **benchmark** means a YAML entry, or one suite class. Adding an **OS** means one `Worker` subclass. None of these touch the orchestration or the steps.

### Execution model

A **case** is one *(host, benchmark)* pair. Cases are ordered by **host → position in that host's plan → step**. Within a host, everything runs strictly in sequence. Across hosts, everything can run in parallel.

```mermaid
sequenceDiagram
  participant C as Controller (one xdist process per host)
  participant W as Worker
  Note over C,W: test_init
  C->>W: install git if missing, then git clone / pull (or copy from share)
  Note over C,W: test_setup
  C->>W: is_installed? if not: install deps + build (jobs scale to RAM)
  C->>W: write registry.json
  C->>W: read boot_id
  C->>W: start sysprep.sh (setsid, then systemctl reboot)
  C-->>C: wait for SSH port to close, then reopen
  C->>W: read boot_id again (must differ)
  Note over C,W: test_execute
  loop run 1..N
    C->>W: run_pass: cd runs/<bench>/runN, timeout cmd > stdout.log
    C-->>C: cooldown
  end
  C->>W: tar runs/<bench>, copy back, plus artifact_paths and system logs since start
  C-->>C: parse each runN/<result_file>, write <host>_<bench>.csv
  Note over C,W: test_cleanup
  C->>W: rm runs/<bench>
  C->>W: uninstall only if next benchmark's suite differs
```

**Skip-on-failure** is implemented with two hooks. `pytest_runtest_makereport` records the first failed step on the `Case` object. `pytest_runtest_setup` then skips the later steps of that case, except cleanup. Fixture errors, such as an unreachable host, count as failures too.

### Parallel execution

* pytest-xdist starts N processes. Every item of a case is marked `xdist_group(<hostname>)`, and the scheduler is forced to **`loadgroup`**. So **all of a host's items go to one process, in order**, and different hosts run in different processes at the same time.
* With `-n N`, `conftest.py` changes xdist's default `load` to `loadgroup`. It rejects other `--dist` modes, because they would split one host's steps across processes.
* **Worker-side gotcha (fixed and covered by a regression test):** xdist worker processes re-read the original command line, so they never see that change. Unless `config.option.loadgroup = True` is set on them, they don't tag items with their group. The scheduler then quietly behaves like `load`, and one host's steps run in two processes at once. `tests/integration/test_pipeline.py[parallel]` checks that each host stays in a single process and that the hosts use different processes.
* **One session folder:** only the controller process creates `results/<timestamp>/`. It hands the path to each xdist worker through `workerinput` (`pytest_configure_node`). The controller writes `summary.csv` in `pytest_sessionfinish` after all workers finish, by reading every `<host>/<host>_*.csv`.
* **Isolation:** each process has its own SSH connections and its own `Case` objects. Each host has its own results folder and its own `controller.log`. Processes share no mutable state.
* **Scale:** one process and one SSH connection per busy host. Most of the time is spent waiting on the workers (builds, runs, reboots), so the controller's CPU is rarely the limit. Use `-n` up to the number of hosts. Reboots are independent per host.

### Low-level design

```mermaid
classDiagram
  class Worker {
    <<abstract>>
    +host: Host
    +workdir: str
    +log: Logger
    +run(cmd, timeout, check) CmdResult
    +sudo(cmd)
    +put(local, remote)
    +get(remote, local)
    +run_pass(cmd, cwd, timeout) int
    +fetch_dir(remote, local)
    +boot_id() str
    +reboot_and_wait()
    +now() float
    +system_logs(since) dict
    +sysinfo() str
    +reachable() bool
  }
  class LinuxWorker
  class LocalWorker
  class WindowsWorker {
    phase 2
  }
  Worker <|-- LinuxWorker
  Worker <|-- LocalWorker
  Worker <|-- WindowsWorker

  class Benchmark {
    <<abstract>>
    +name: str
    +suite: str
    +parser: Parser
    +result_file: str
    +os_support: tuple
    +init(w) / install(w) / is_installed(w)
    +run_command(w) str
    +uninstall(w)
    +artifact_paths(w) list
    +parse(text) Metrics
    +register(w) / unregister(w)
  }
  class Glmark2
  class SelfTest
  Benchmark <|-- Glmark2
  Benchmark <|-- SelfTest

  class Parser {
    <<protocol>>
    +parse(text) dict
  }
  class RegexParser
  class JsonParser
  class XmlParser
  class MultiParser
  Parser <|.. RegexParser
  Parser <|.. JsonParser
  Parser <|.. XmlParser
  Parser <|.. MultiParser
  Benchmark --> Parser : uses
  Benchmark ..> Worker : drives
```

**Module map**

| Path | Contents |
|---|---|
| `benchlab/inventory.py` | `Host` dataclass, load/save `hosts.yaml`, controller key creation |
| `benchlab/discover.py` | Threaded TCP port scan (22/5985/3389/445), reverse DNS plus the remote `hostname`, onboarding prompts |
| `benchlab/remote/base.py` | `Worker` ABC, `reboot_and_wait`, `fetch_dir` (single tar transfer, safe extraction), command logging |
| `benchlab/remote/linux.py` | Fabric/SSH implementation, package-manager detection (apt/pacman/dnf/zypper), journal and kernel logs, sysinfo |
| `benchlab/remote/local.py` | Fake worker on the controller, for dry runs and integration tests |
| `benchlab/remote/__init__.py` | `get_worker(host)` factory and one-time password onboarding |
| `benchlab/benchmarks/__init__.py` | `@register_suite`, catalogue loader, `plan()`, `should_uninstall()` |
| `benchlab/benchmarks/catalogue.yaml` | Named benchmarks (suite + options) |
| `benchlab/benchmarks/{glmark2,selftest}.py` | Suites |
| `benchlab/parsers.py` | Parser strategies |
| `benchlab/collect.py` | Copying back run dirs, artifacts and system logs |
| `benchlab/results.py` | Session folders, per-host CSV, `summary.csv` |
| `tests/conftest.py` | Orchestration (options, cases, ordering, xdist, fixtures, logging) |
| `tests/test_benchmarks.py` | The four steps |
| `scripts/sysprep.sh` | Pre-reboot hook + reboot |

#### Benchmark model: suite vs benchmark

* A **suite** is the unit of installation: a Python class registered with `@register_suite("name")`. Modules in `benchlab/benchmarks/` are imported automatically, so registration needs no central list.
* A **benchmark** is a named workload of a suite, declared as data in `catalogue.yaml`. Its `options` are passed to the suite class's constructor. Loading fails early on an unknown suite or a duplicate name.
* `plan(benches, order)`: `given` keeps the order from the command line. `suite` is a stable sort by each suite's first appearance, so `A1 B1 A2` becomes `A1 A2 B1`, and suite A is installed once instead of twice.
* `should_uninstall(current, next)` returns true when there's no next benchmark or the next one's suite is different. It looks at the **per-host plan**, so it stays correct when hosts run in parallel.
* `registry.json` on each worker records which suites are installed, with their path and version, for anyone inspecting the box.

#### Parsing

* Parsers are **pure** (text → ordered `{metric: float}`), so they're unit-tested against stored real logs without hardware (`tests/unit/samples/`).
* `RegexParser` rules map **name templates** to capture groups (`"{scene} {opts} FPS" → "fps"`). One rule can emit several metrics per match, and metric order follows the output. Non-numeric captures such as `Unsupported` are dropped. Numbers like `1,234` are accepted, and whitespace in names is normalised.
* `JsonParser` uses dotted paths, where integer parts index into lists. `XmlParser` uses ElementTree XPath, with `/@attr` for attributes. Both return `{}` on malformed input instead of raising, and the execute step then fails with "no metrics parsed" and the path to the log.
* A benchmark's `result_file` names the file in each run dir to parse. The default is `stdout.log`; set it to, for example, `result.xml` for tools that write result files.
* **CSV:** one row per metric, in order of first appearance across runs, with columns `Run1…RunN, Avg`. If a metric is missing from a run, that cell is left blank and `Avg` is the mean of the values present.

#### Reboot handling

`reboot_and_wait()` (OS-independent):
1. Read `boot_id` (Linux: `/proc/sys/kernel/random/boot_id`).
2. Start `sysprep` **detached** (`setsid nohup … &`) so it survives the SSH session closing. The script waits 3 s, then reboots.
3. Poll the SSH port until it **closes**, for up to 180 s. A very fast reboot that's missed here is still caught by step 4.
4. Poll until the port **opens and `boot_id` differs**, for up to 900 s. sshd refusing logins during boot counts as "not yet".

A reboot counts as successful **only when the boot ID has changed**. A port that comes back on its own isn't enough. On hardware, a Pi Zero 2 W took about 57 s.

#### Log collection

* Every pass runs with **its own run dir as the working directory**, so files the benchmark writes, as well as `stdout.log`, end up in `runs/<bench>/runN/`.
* After the passes finish, or fail, `collect_execution()` runs in a `finally:` block. It **tars the whole run tree** on the worker, transfers it once and unpacks it with `tarfile`'s `filter="data"`, which rejects absolute paths and `..` entries. Then it fetches the suite's `artifact_paths()` and the OS logs from the start of execution onward. Collection never raises; problems are written to the log, so one missing file can't hide a result.
* `controller.log` (per host) records every command the controller ran on that host, with exit code, stdout and stderr. That includes full build output, which is how install failures get diagnosed.

#### Security

* **Passwords** are used once, in memory, and never written to disk. Later access uses a dedicated ed25519 key, `inventory/controller_key`, which is gitignored.
* **Sudo:** onboarding installs `/etc/sudoers.d/benchlab` (`<user> ALL=(ALL) NOPASSWD: ALL`) after checking it with `visudo -c`. That's broad. A hardened setup could limit it to `systemctl reboot`, the package manager and `journalctl`.
* **Host keys:** Fabric accepts unknown host keys automatically (paramiko `AutoAddPolicy`). Pinning keys at onboarding is on the roadmap. Until then, use this only on a trusted network.
* Usernames are checked against a strict pattern before going into sudoers. Remote paths are shell-quoted. Archive extraction is sandboxed.

#### Testing strategy

| Layer | Where | Needs |
|---|---|---|
| Parsers, CSV maths, catalogue, plan, reboot polling | `tests/unit/` | nothing |
| Full pipeline, serial and `-n 2`, failure path | `tests/integration/` (real conftest + steps against 2 `os: local` hosts) | nothing |
| Real devices | `tests/test_benchmarks.py` with `--hosts` | workers |

The integration suite asserts the results layout, the CSV values, that the suite is kept between same-suite benchmarks and uninstalled at the end, that extra files are collected, that workers are cleaned up, that each host's steps run strictly in order, that each host stays in a single process with different hosts in different processes, and that logs are collected even when a pass crashes.

### Windows plan (phase 2)

The `WindowsWorker` will implement the same interface over the **OpenSSH Server** built into Windows 10/11, running PowerShell:

| Interface | Windows implementation |
|---|---|
| `run` / `sudo` | `powershell -NoProfile -Command …` (the account is a local admin) |
| `boot_id` | `(Get-CimInstance Win32_OperatingSystem).LastBootUpTime` |
| `_launch_sysprep` | `scripts/sysprep.ps1` → `Restart-Computer -Force` |
| `run_pass` | GUI/DirectX benchmarks must run in the **logged-in desktop session**, not the SSH session. Use a scheduled task with `/IT` for the autologon user, and wait for it to exit. |
| `_archive_dir` | `Compress-Archive` (zip), or `tar.exe`, which ships with Windows 10+ |
| `system_logs` | `Get-WinEvent` (System and Application) since the start of execution |
| onboarding | Key goes in `C:\ProgramData\ssh\administrators_authorized_keys` with restricted ACLs |

Suites such as 3DMark then declare `os_support = ("windows",)`, use `XmlParser` on the exported result, and list the 3DMark Documents folder in `artifact_paths()`. Fire Strike and Night Raid become two catalogue entries of `suite: 3dmark`, so cleanup keeps 3DMark installed between them.

### Roadmap / known limits

* Windows worker and a first Windows suite (phase 2)
* Pin SSH host keys at onboarding, and a narrower sudoers rule
* `wayland` display mode for glmark2 (current desktops, Raspberry Pi OS with desktop)
* Optional live progress console for `-n` runs (xdist hides `-s` output; `controller.log` has everything)
* Pre-flight checks before long runs: DRM connector connected, disk space, GPU present
