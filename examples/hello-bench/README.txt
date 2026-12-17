hello-bench: the smallest "custom" benchmark, to copy when onboarding your own.

benchlab copies this whole folder to each worker, runs install.sh / install.ps1 inside it
once, then runs bench.sh / bench.ps1 for every pass. See the `hello-bench` entry in
benchlab/benchmarks/catalogue.yaml and "Onboarding a new benchmark" in README.md.

It times a busy loop (CPU only, no GPU) and prints:
    Score: <iterations per second>
    Time ms: <milliseconds>
