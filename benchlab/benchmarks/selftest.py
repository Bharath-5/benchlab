"""selftest - a fake suite that exercises the whole pipeline in seconds, no GPU needed.

Use with an `os: local` inventory host for a dry run of the framework itself:

    pytest --hosts <local-host> --benchmarks selftest-a,selftest-b --runs 3 --cooldown 0
"""
from __future__ import annotations

from benchlab.benchmarks import register_suite
from benchlab.benchmarks.base import Benchmark
from benchlab.parsers import RegexParser, Rule
from benchlab.remote import Worker


@register_suite("selftest")
class SelfTest(Benchmark):
    parser = RegexParser([
        Rule(r"^Score:\s*(?P<v>[\d.]+)", {"Score": "v"}),
        Rule(r"^(?P<k>\w+) fps:\s*(?P<v>[\d.]+)", {"{k} FPS": "v"}),
    ])
    os_support = ("linux", "windows", "local")
    run_timeout = 60

    def __init__(self, name: str, score: float = 100, fail: bool = False, seconds: int = 0):
        super().__init__(name, score=score, fail=fail, seconds=seconds)
        self.score, self.fail, self.seconds = score, fail, int(seconds)   # seconds: per pass

    def init(self, w: Worker) -> None:
        w.make_dir(w.join(w.workdir, "src"))

    def install(self, w: Worker) -> None:
        w.make_dir(self.suite_dir(w))
        w.write_text(w.join(self.suite_dir(w), "installed"), "yes\n")

    def is_installed(self, w: Worker) -> bool:
        return w.exists(w.join(self.suite_dir(w), "installed"))

    def uninstall(self, w: Worker) -> None:
        w.remove(self.suite_dir(w))
        self.unregister(w)

    def run_command(self, w: Worker) -> str:
        # Prints a score that grows with the run number (run1 -> +1 ...) so Avg is meaningful,
        # and writes an extra file to show that artifacts are collected.
        if w.host.os == "windows":
            if self.fail:
                return "[Console]::Error.WriteLine('simulated crash'); exit 3"
            return (f"Start-Sleep -Seconds {self.seconds}\n"
                    f"$n = [int]((Split-Path -Leaf (Get-Location).Path) -replace '\\D', '')\n"
                    f"\"Score: $({int(self.score)} + $n)\"\n"
                    f"\"scene fps: $(60 + $n)\"\n"
                    f"Set-Content -Path details.txt -Value 'extra detail'")
        if self.fail:
            return "echo 'simulated crash' >&2; exit 3"
        return (f"sleep {self.seconds};"
                f" n=$(( $(basename $PWD | tr -dc 0-9) ));"
                f" echo \"Score: $(( {int(self.score)} + n ))\";"
                f" echo \"scene fps: $(( 60 + n ))\";"
                f" echo 'extra detail' > details.txt")
