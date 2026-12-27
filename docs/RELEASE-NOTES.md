BenchLab's first release. It runs graphics benchmarks on many Linux and Windows machines from one PC over SSH, and brings the results
home into one table. Use it from the browser or the command line.

**To install** (on a Linux PC with Python 3.11.4 or newer):

```bash
git clone --branch v0.3.0 https://github.com/Bharath-5/benchlab && cd benchlab
python3 -m venv .venv && .venv/bin/pip install -e . && source .venv/bin/activate
benchlab-gui
```

The [README](https://github.com/Bharath-5/benchlab#readme) shows how to prepare the machines you want to test.

**What it does**
- Finds machines on your network, and installs, runs and removes benchmarks on them, with a restart first.
- Repeats each benchmark, warns about noisy results, and compares machines and earlier sessions.
- Continues an interrupted session where it stopped.
- Benchmarks: glmark2, vkmark, WinSAT, your own programs, and [SpacePixel](https://github.com/Bharath-5/spacepixel) 1.0.2, which measures
  GPU speed with Vulkan, OpenCL and Direct3D 11 and 12, and checks whether the drivers give correct results.

**Tested on** a Raspberry Pi Zero 2 W (glmark2) and a Windows 11 laptop with an NVIDIA and an Intel GPU (SpacePixel, WinSAT, restart).

**Not tested yet:** automatic login on Windows after the restart, vkmark on real hardware, SpacePixel on a Linux machine over the
network, and AMD graphics cards. Reports are very welcome.
