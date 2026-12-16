# Progress / resume checkpoint

To resume, tell Claude: "continue from PROGRESS.md".
Plan: ~/.claude/plans/i-want-to-create-dynamic-cook-of-d511f977-ba5c-41b6-baa7-b674e2ea05ad.md

## Decisions
- No Kubernetes. The controller runs pytest and drives the workers over SSH (fabric). Reasons: reboots, Windows client/GUI limits, and overhead.
- Passwords are used once to install the controller key, `inventory/controller_key`, which is gitignored. Passwords are never stored.
- The first benchmark is glmark2. `glmark2-shading` shares its suite, which demonstrates the keep-installed cleanup logic.

## Status
- [x] M1 skeleton, inventory (`benchlab/inventory.py`), discovery + onboarding (`benchlab/discover.py`)
- [x] M2 LinuxWorker (`benchlab/remote/linux.py`), `scripts/sysprep.sh`, `reboot_and_wait` (`remote/base.py`)
- [x] M3 Benchmark ABC + glmark2 + CSV writer, plus unit tests (8 passing)
- [~] M4 conftest wiring is done and checked offline (ordering, skip-on-failure, cleanup always runs).
      Worker `rpi` (Pi Zero 2 W, Debian 13, 415 MB RAM, vc4, display=drm) has been onboarded.
      Verified on hardware: key SSH, passwordless sudo, reboot_and_wait (57 s, boot_id changed).
      HDMI was forced on (`video=HDMI-A-1:1280x720@60D`); the original is backed up at
      /boot/firmware/cmdline.txt.benchlab.bak on the Pi.
      **TODO: full pytest run on rpi** (the glmark2 build with -j1 may take 30-60 min).
- [ ] M5 WindowsWorker (OpenSSH + PowerShell), `sysprep.ps1`, `LastBootUpTime`, Windows onboarding
      (key into `C:\ProgramData\ssh\administrators_authorized_keys`), GUI runs through a scheduled task `/IT` + autologon
- [ ] M6 first Windows benchmark + a suite-sharing check

## Known gaps / ideas
- No `wayland` display mode yet (offered to the user, not yet requested).
- Hosts run one after another. pytest-xdist with `--dist loadgroup` (one group per host) would run them in parallel.
- `remote/windows.py` doesn't exist yet, so `get_worker` raises ImportError for `os: windows`.
