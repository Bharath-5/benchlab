# Progress / resume checkpoint

To resume, tell Claude: "continue from PROGRESS.md". README.md Part 2 has the design, Part 3 the developer guide.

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
- [x] Hardware re-check of the scale-out changes on rpi (2026-12-16): selftest-a/b with 2 reboots,
      logs + journal/kernel logs + sysinfo collected, suite kept between a and b, then uninstalled.
- [x] Readability refactor + open-source prep: planning.py, OS-neutral Worker file ops,
      onboarding module (sudoers mktemp fix), reparse tool, LICENSE (MIT), CI, README Windows setup
      + developer guide. 23 offline tests + ruff clean.
- [ ] **glmark2 parser bug (fixed in code, old CSV still wrong):** results/20261216-174527/rpi/rpi_glmark2.csv
      lacks the 14 scenes whose options contain ':' (19 of 33 scenes + score). Fix it with
      `benchlab-reparse results/20261216-174527` (old CSV is kept as .bak).
- [ ] M5 WindowsWorker (plan in README "Windows plan")
- [ ] M6 first Windows suite (3DMark/Unigine) + suite-sharing check

## Pi notes
- HDMI was forced on for DRM: `video=HDMI-A-1:1280x720@60D` in /boot/firmware/cmdline.txt.
  The original is at /boot/firmware/cmdline.txt.benchlab.bak on the Pi.
- results/20261216-193140/ is a leftover from a failed attempt while the Pi was offline (it holds only a 2-line controller.log). It is safe to delete.

## Known gaps
See the README "Roadmap / known limits".
