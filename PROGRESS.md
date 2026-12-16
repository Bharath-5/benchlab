# Progress / resume checkpoint

To resume, tell Claude: "continue from PROGRESS.md". README.md Part 2 has the full design.

## Decisions
- No Kubernetes. The controller runs pytest and drives the workers over SSH (fabric). Reasons: reboots, Windows client/GUI limits, and overhead.
- Passwords are used once to install the controller key, `inventory/controller_key` (gitignored). They are never stored.
- Suites are Python classes (`@register_suite`); benchmarks are YAML entries (`catalogue.yaml`).
- Parsers are declarative strategies (`parsers.py`: Regex/Json/Xml/Multi).
- Parallel runs use pytest-xdist `loadgroup` with one group per host. Workers must set `config.option.loadgroup = True` (see the README gotcha).

## Status
- [x] M1 discovery + onboarding + inventory
- [x] M2 LinuxWorker, sysprep.sh, reboot_and_wait (verified on hardware: 57 s on rpi)
- [x] M3 Benchmark model, glmark2, CSV
- [x] M4 full glmark2 run on `rpi` (Pi Zero 2 W, display=drm): 31 min, score ~254,
      results in results/20261216-174527/
- [x] Scale-out: registry/catalogue, parsers, parallel hosts, per-host log/artifact collection,
      summary.csv, LocalWorker + selftest suite, integration tests (20 offline tests pass)
- [ ] **Hardware re-check of the scale-out changes on rpi.** The Pi was offline when they were finished.
      Run: `pytest -v -s --hosts rpi --benchmarks selftest-a,selftest-b --runs 3 --cooldown 5`
      (takes a few minutes: 2 reboots, no build). Then check results/<session>/rpi/ for
      run_logs/, system/journal.log, system/kernel.log, sysinfo.txt, controller.log.
- [ ] M5 WindowsWorker (plan in README "Windows plan")
- [ ] M6 first Windows suite (3DMark/Unigine) + suite-sharing check

## Pi notes
- HDMI was forced on for DRM: `video=HDMI-A-1:1280x720@60D` in /boot/firmware/cmdline.txt.
  The original is at /boot/firmware/cmdline.txt.benchlab.bak on the Pi.
- results/20261216-193140/ is a leftover from a failed attempt while the Pi was offline (it holds only a 2-line controller.log). It is safe to delete.

## Known gaps
See the README "Roadmap / known limits".
