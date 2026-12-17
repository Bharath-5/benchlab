"""custom - a benchmark you already have on the controller, described only in catalogue.yaml.

For a benchmark that lives in a folder on the controller (a portable build, an installer, a
script, a zip you unpacked) no Python is needed. benchlab copies the folder to each worker,
runs your install command there once, runs your run command for every pass, and parses
the output with the rules you give:

    - name: mybench
      suite: custom
      options:
        source: ~/benchmarks/mybench        # on the controller: a folder or a single file
        linux:
          install: ./install.sh             # optional; runs inside the copied folder
          run: '"$BENCH_SRC/mybench" --quick'
          uninstall: ...                    # optional, before benchlab deletes its folders
        windows:
          install: Start-Process -Wait .\\setup.exe -ArgumentList '/S', "/D=$env:BENCH_PREFIX"
          run: '& "$env:BENCH_PREFIX\\mybench.exe" --quick'
        parser:
          regex:
            - {pattern: 'Score:\\s*(?P<score>[\\d.]+)', metrics: {Score: score}}

Lifecycle
    init       copy `source` to <workdir>/src/<package> (skipped if unchanged since the last
               copy; a changed source also forces a reinstall)
    setup      `install` with cwd = that folder, unless already installed
    execute    `run`, once per pass, with cwd = the pass's run dir
    cleanup    `uninstall`, then both folders are deleted

Every command sees BENCH_SRC (the copied folder), BENCH_PREFIX (an empty folder for the
install, <workdir>/suites/<package>) and BENCH_RUN_DIR (execute only). Linux commands are
bash, Windows commands PowerShell 5.1. `os: local` test hosts use the linux commands.

Benchmarks with the same `package` share one copy and one install (like two variants of one
suite), so they must use the same `source` and `install`. `package` defaults to `name`.
"""
from __future__ import annotations

import re
import shlex
from pathlib import Path

from benchlab.benchmarks import SUITES, register_suite
from benchlab.benchmarks.base import Benchmark
from benchlab.inventory import PROJECT_ROOT
from benchlab.parsers import JsonParser, MultiParser, Parser, RegexParser, Rule, XmlParser
from benchlab.remote import Worker

OS_KEYS = ("linux", "windows")
COMMANDS = ("install", "run", "uninstall")
INSTALLED_MARKER = ".benchlab-installed"
_PACKAGE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


def build_parser(spec: dict) -> Parser:
    """Parser from catalogue data: any of `regex` (list of {pattern, metrics}), `json`
    ({metric: dotted.path}) and `xml` ({metric: xpath}); several are merged in that order."""
    if not isinstance(spec, dict) or not spec:
        raise ValueError("parser: give at least one of regex, json, xml")
    if unknown := set(spec) - {"regex", "json", "xml"}:
        raise ValueError(f"parser: unknown kind {', '.join(sorted(unknown))} (use regex, json, xml)")
    parts: list[Parser] = []
    if "regex" in spec:
        rules = []
        for r in spec["regex"]:
            rule = Rule(r["pattern"], dict(r["metrics"]))
            if missing := set(rule.metrics.values()) - set(rule._re.groupindex):
                raise ValueError(f"parser: pattern {r['pattern']!r} has no group "
                                 f"named {', '.join(sorted(missing))}")
            rules.append(rule)
        parts.append(RegexParser(rules))
    if "json" in spec:
        parts.append(JsonParser(dict(spec["json"])))
    if "xml" in spec:
        parts.append(XmlParser(dict(spec["xml"])))
    return parts[0] if len(parts) == 1 else MultiParser(parts)


@register_suite("custom")
class Custom(Benchmark):
    parser = RegexParser([])          # replaced per instance from `parser:`

    def __init__(self, name: str, *, source: str, parser: dict, package: str | None = None,
                 linux: dict | None = None, windows: dict | None = None,
                 result_file: str = "stdout.log", run_timeout: float = 1800,
                 install_timeout: float = 3600):
        super().__init__(name, source=source, package=package, linux=linux, windows=windows,
                         parser=parser, result_file=result_file, run_timeout=run_timeout,
                         install_timeout=install_timeout)
        self.package = package or name
        if not _PACKAGE.match(self.package):
            raise ValueError(f"{name}: package {self.package!r} may only use letters, digits, . _ -")
        if self.package in SUITES:
            raise ValueError(f"{name}: package {self.package!r} clashes with the built-in suite "
                             f"of that name; pick another")
        self.suite = self.package                       # the install unit, for planning/cleanup
        self.commands = {"linux": linux or {}, "windows": windows or {}}
        for os_name, cmds in self.commands.items():
            if unknown := set(cmds) - set(COMMANDS):
                raise ValueError(f"{name}: {os_name}: unknown key(s) {', '.join(sorted(unknown))} "
                                 f"(expected {', '.join(COMMANDS)})")
            if cmds and not cmds.get("run"):
                raise ValueError(f"{name}: {os_name}: 'run' is required")
        supported = [o for o in OS_KEYS if self.commands[o]]
        if not supported:
            raise ValueError(f"{name}: give commands for linux, windows or both")
        self.os_support = tuple(supported + (["local"] if "linux" in supported else []))
        self.source = source
        self.parser = build_parser(parser)
        self.result_file = result_file
        self.run_timeout = float(run_timeout)
        self.install_timeout = float(install_timeout)

    # --- paths ---------------------------------------------------------------
    def source_path(self) -> Path:
        return self.resolve_source(self.source)

    @staticmethod
    def resolve_source(source: str) -> Path:
        """`source` on the controller; relative paths are relative to the benchlab folder."""
        p = Path(source).expanduser()
        return p if p.is_absolute() else PROJECT_ROOT / p

    def src_dir(self, w: Worker) -> str:
        return w.join(w.workdir, "src", self.package)

    def _marker(self, w: Worker) -> str:
        return w.join(self.suite_dir(w), INSTALLED_MARKER)

    def _cmd(self, w: Worker, key: str) -> str:
        os_name = "windows" if w.host.os == "windows" else "linux"
        return self.commands[os_name].get(key, "")

    def _with_env(self, w: Worker, cmd: str, cwd: str | None = None) -> str:
        env = {"BENCH_SRC": self.src_dir(w), "BENCH_PREFIX": self.suite_dir(w)}
        if w.host.os == "windows":
            lines = [f"$env:{k} = '{v.replace(chr(39), chr(39) * 2)}'" for k, v in env.items()]
            lines.append("$env:BENCH_RUN_DIR = (Get-Location).Path")
            if cwd:
                lines.append(f"Set-Location -LiteralPath '{cwd.replace(chr(39), chr(39) * 2)}'")
            return "\n".join([*lines, cmd])
        exports = " ".join(f"{k}={shlex.quote(v)}" for k, v in env.items())
        cd = f"cd {shlex.quote(cwd)} && " if cwd else ""
        return f'export {exports} BENCH_RUN_DIR="$PWD"; {cd}{cmd}'

    # --- lifecycle -----------------------------------------------------------
    def init(self, w: Worker) -> None:
        w.make_dir(w.join(w.workdir, "src"))
        if w.put_dir(self.source_path(), self.src_dir(w)):
            w.remove(self._marker(w))                   # new source: install it again

    def install(self, w: Worker) -> None:
        w.remove(self.suite_dir(w))                     # clean slate after a failed attempt
        w.make_dir(self.suite_dir(w))
        if cmd := self._cmd(w, "install"):
            w.run(self._with_env(w, cmd, cwd=self.src_dir(w)), timeout=self.install_timeout)
        w.write_text(self._marker(w), "installed\n")

    def is_installed(self, w: Worker) -> bool:
        return w.exists(self._marker(w))

    def version(self, w: Worker) -> str:
        digest = (w.read_text(w.join(self.src_dir(w), ".benchlab-source")) or "").strip()
        return f"source {digest[:12]}" if digest else "unknown"

    def run_command(self, w: Worker) -> str:
        return self._with_env(w, self._cmd(w, "run"))

    def uninstall(self, w: Worker) -> None:
        if (cmd := self._cmd(w, "uninstall")) and w.exists(self.src_dir(w)):
            r = w.run(self._with_env(w, cmd, cwd=self.src_dir(w)), timeout=self.install_timeout,
                      check=False)
            if not r.ok:
                w.log.warning("%s: uninstall command exited %s; removing folders anyway",
                              self.name, r.exit_code)
        w.remove(self.suite_dir(w))
        w.remove(self.src_dir(w))
        self.unregister(w)
