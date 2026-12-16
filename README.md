# benchlab

A controller PC runs pytest and drives the worker machines over SSH. The benchmarks run natively on the workers, with no Kubernetes involved.

## Quick start (Linux workers)
```bash
python3 -m venv .venv && .venv/bin/pip install -e .
source .venv/bin/activate

# 1. find workers, pick which to add, give user/password once (installs key + sudoers drop-in)
python -m benchlab.discover --subnet 192.168.1.0/24

# 2. offline unit tests
pytest tests/unit

# 3. run benchmarks
pytest -v -s --hosts all --benchmarks glmark2,glmark2-shading --runs 3 --cooldown 60
#   --hosts box1,box2   pick specific inventory hosts
#   --skip-reboot       debug without sysprep reboots
```
Results are written to `results/<timestamp>/<hostname>/`:
- `<hostname>_<benchmark>.csv`, with columns Metric, Run1, Run2, Run3 and Avg
- `run_logs/<benchmark>/run{1,2,3}.log`

## Per-case steps (`tests/test_benchmarks.py`)
| Step | What it does |
|---|---|
| init | `git clone` the benchmark. The commented-out code in `Glmark2.init` shows how to copy from a CIFS/NFS share instead. |
| setup | Install the suite unless it's already there, register it in `~/benchlab/registry.json`, then run `scripts/sysprep.sh` to reboot and wait for a new boot_id. |
| execute | Run N passes, copy the logs back, parse them, and write the CSV. |
| cleanup | Delete the run logs. Uninstall the suite only if the next benchmark on that host uses a different suite. |

## Worker requirements (Linux)
- `sshd` running, and a user with sudo (onboarding sets up NOPASSWD).
- `display: x11`: the benchmark user must be auto-logged-in to a desktop on `:0`.
- `display: drm`: headless. The user needs to be in the `video` and `render` groups, with no compositor on the active VT.
  DRM also needs a *connected* display output. On a headless box, either plug in an HDMI dummy plug
  or force the connector on from the kernel command line. On a Raspberry Pi, append
  `video=HDMI-A-1:1280x720@60D` to `/boot/firmware/cmdline.txt`, then reboot.
  You can check it with `cat /sys/class/drm/card*-HDMI*/status`, which should print `connected`.

## Adding a benchmark
Subclass `benchlab.benchmarks.base.Benchmark` and give it `name` and `suite`, plus `init`, `install`, `is_installed`, `run_command`, `parse` and `uninstall`. Then add it to `CATALOGUE` in `benchlab/benchmarks/__init__.py`, and put a sample log and a parse test in `tests/unit`.
