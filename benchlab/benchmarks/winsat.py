"""WinSAT - the Windows System Assessment Tool, built into Windows 10/11.

Nothing to download, install or license, which makes it a good first Windows suite. `winsat
formal` runs the full assessment (including Direct3D graphics tests in a window, so it
needs the desktop session and administrator rights); the scores are then read from the
Win32_WinSAT class. Takes a few minutes and refuses to run on battery power.
"""
from __future__ import annotations

from benchlab.benchmarks import register_suite
from benchlab.benchmarks.base import Benchmark
from benchlab.parsers import RegexParser, Rule
from benchlab.remote import Worker

SCORES = ["CPUScore", "D3DScore", "DiskScore", "GraphicsScore", "MemoryScore", "WinSPRLevel"]

# Scores are printed with the invariant culture: "9.9", never "9,9" on e.g. German Windows.
RUN = """winsat.exe ASSESSMENT
if ($LASTEXITCODE) { exit $LASTEXITCODE }
$s = Get-CimInstance Win32_WinSAT
foreach ($name in @(NAMES)) {
    '{0}: {1}' -f $name, ([double]$s.$name).ToString([Globalization.CultureInfo]::InvariantCulture)
}"""


@register_suite("winsat")
class WinSAT(Benchmark):
    parser = RegexParser([Rule(r"^(?P<name>\w+): (?P<value>[\d.]+)\s*$", {"{name}": "value"})])
    os_support = ("windows",)

    def __init__(self, name: str, assessment: str = "formal"):
        super().__init__(name, assessment=assessment)
        if not assessment.isalnum():
            raise ValueError(f"unexpected WinSAT assessment {assessment!r}")
        self.assessment = assessment

    def init(self, w: Worker) -> None:
        # Built in: nothing to fetch. For a suite whose installer lives on a network share:
        #
        # share = r"\\fileserver\benchmarks"
        # dest = w.join(w.workdir, "src", "mysuite")
        # w.run(f"net use {share} /user:DOMAIN\\svc-bench '<password>'")   # if the share needs it
        # w.run(f"Copy-Item -Recurse -Force -LiteralPath '{share}\\mysuite' -Destination '{dest}'")
        # w.run(f"net use {share} /delete /y")
        pass

    def install(self, w: Worker) -> None:
        pass                                            # part of Windows

    def is_installed(self, w: Worker) -> bool:
        return w.run("Test-Path (Join-Path $env:windir 'System32\\WinSAT.exe')"
                     ).stdout.strip() == "True"

    def uninstall(self, w: Worker) -> None:
        self.unregister(w)                              # never remove a Windows component

    def run_command(self, w: Worker) -> str:
        names = ", ".join(f"'{s}'" for s in SCORES)
        return RUN.replace("ASSESSMENT", self.assessment).replace("NAMES", names)
