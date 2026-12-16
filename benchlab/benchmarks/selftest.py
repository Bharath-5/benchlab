"""selftest - a fake suite that exercises the whole pipeline in seconds, no GPU needed.

Use with an `os: local` inventory host for a dry run of the framework itself:

    pytest --hosts <local-host> --benchmarks selftest-a,selftest-b --runs 3 --cooldown 0
"""
from __future__ import annotations

import shlex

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
    os_support = ("linux", "local")
    run_timeout = 60

    def __init__(self, name: str, score: float = 100, fail: bool = False):
        super().__init__(name, score=score, fail=fail)
        self.score, self.fail = score, fail

    def init(self, w: Worker) -> None:
        w.run(f"mkdir -p {shlex.quote(w.join(w.workdir, 'src'))}")

    def install(self, w: Worker) -> None:
        d = shlex.quote(self.suite_dir(w))
        w.run(f"mkdir -p {d} && touch {d}/installed")

    def is_installed(self, w: Worker) -> bool:
        return w.exists(w.join(self.suite_dir(w), "installed"))

    def uninstall(self, w: Worker) -> None:
        w.run(f"rm -rf {shlex.quote(self.suite_dir(w))}")
        self.unregister(w)

    def run_command(self, w: Worker) -> str:
        if self.fail:
            return "echo 'simulated crash' >&2; exit 3"
        # Small jitter per run so Avg is meaningful; writes an extra file to show artifact pickup.
        return (f"n=$(( $(basename $PWD | tr -dc 0-9) ));"
                f" echo \"Score: $(( {int(self.score)} + n ))\";"
                f" echo \"scene fps: $(( 60 + n ))\";"
                f" echo 'extra detail' > details.txt")
