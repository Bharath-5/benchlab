"""Suite registry and benchmark catalogue.

    @register_suite("glmark2")
    class Glmark2(Benchmark): ...

catalogue.yaml then turns suites into named benchmarks:

    - name: glmark2-shading
      suite: glmark2
      options: {scenes: [shading]}

Every module in this package (except base) is imported on first use of the catalogue, so a
new suite file registers itself just by existing.

Two catalogue files are merged:
    benchlab/benchmarks/catalogue.yaml   built in, tracked by git
    inventory/benchmarks.yaml            yours: machine-specific, gitignored, written by the
                                         GUI's "New benchmark" form (BENCHLAB_LOCAL_CATALOGUE
                                         overrides the path)
A name may appear only once in each. If one of yours has the name of a built-in benchmark
(e.g. a later benchlab added a benchmark you had already defined), yours is used and a
warning says so. A broken entry in your file is skipped with a warning; it never stops
the built-in benchmarks from loading.
"""
from __future__ import annotations

import importlib
import logging
import os
import pkgutil
import re
from functools import cache
from pathlib import Path

import yaml

from benchlab.benchmarks.base import Benchmark
from benchlab.inventory import PROJECT_ROOT

CATALOGUE_FILE = Path(__file__).with_name("catalogue.yaml")
LOCAL_CATALOGUE = Path(os.environ.get("BENCHLAB_LOCAL_CATALOGUE",
                                      PROJECT_ROOT / "inventory" / "benchmarks.yaml"))
LOCAL_HEADER = """\
# Your own benchmarks (machine-specific, gitignored). Same format as
# benchlab/benchmarks/catalogue.yaml; see README "Onboarding a new benchmark".
# The GUI's "New benchmark" form rewrites this file: comments other than this one are lost.
"""
SUITES: dict[str, type[Benchmark]] = {}
# Benchmark names become folder names on the controller and the workers
# (<workdir>/runs/<name>, which cleanup deletes): no "/", "\\", ".." or spaces.
NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
# What was wrong with inventory/benchmarks.yaml the last time the catalogue was loaded.
PROBLEMS: list[str] = []
log = logging.getLogger("benchlab.benchmarks")


def register_suite(name: str):
    def deco(cls: type[Benchmark]) -> type[Benchmark]:
        if name in SUITES and SUITES[name] is not cls:
            raise ValueError(f"suite {name!r} registered twice")
        cls.suite = name
        SUITES[name] = cls
        return cls
    return deco


def _import_suite_modules() -> None:
    """Import every module in this package so their @register_suite decorators run."""
    for mod in pkgutil.iter_modules(__path__):
        if mod.name not in ("base",):
            importlib.import_module(f"{__name__}.{mod.name}")


def build(entry: dict, source: str = "catalogue") -> Benchmark:
    """One catalogue entry -> a Benchmark (validates it)."""
    _import_suite_modules()
    if not isinstance(entry, dict) or not entry.get("name") or not entry.get("suite"):
        raise ValueError(f"{source}: every entry needs a name and a suite")
    name, suite = str(entry["name"]), entry["suite"]
    if not NAME.match(name):
        raise ValueError(f"{source}: benchmark name {name!r} may only use letters, digits, "
                         f". _ - (and must start with a letter or digit)")
    if suite not in SUITES:
        raise ValueError(f"{source}: benchmark {name!r} uses unknown suite {suite!r} "
                         f"(registered: {', '.join(SUITES)})")
    try:
        return SUITES[suite](name, **(entry.get("options") or {}))
    except TypeError as e:                          # unknown or missing option
        raise ValueError(f"{source}: {name}: {e}") from None


def _entries(path: Path) -> list[dict]:
    """The `benchmarks:` list of a catalogue file. ValueError if the file is malformed."""
    if not path.exists():
        return []
    try:
        data = yaml.safe_load(path.read_text()) or {}
    except yaml.YAMLError as e:
        raise ValueError(f"{path}: not valid YAML: {e}") from None
    entries = data.get("benchmarks") if isinstance(data, dict) else None
    if not isinstance(data, dict) or not isinstance(entries or [], list):
        raise ValueError(f"{path}: expected 'benchmarks:' followed by a list of entries")
    return entries or []


def load_catalogue(path: Path = CATALOGUE_FILE, local: Path | None = None,
                   problems: list[str] | None = None) -> dict[str, Benchmark]:
    """Built-in catalogue (any error raises: it ships with benchlab) merged with your own
    (errors are logged, appended to `problems` and the entry is skipped)."""
    out: dict[str, Benchmark] = {}
    for entry in _entries(path):
        b = build(entry, path.name)
        if b.name in out:
            raise ValueError(f"{path.name}: duplicate benchmark name {b.name!r}")
        out[b.name] = b
    if local is None:
        return out

    def problem(msg: str) -> None:
        log.warning("%s", msg)
        if problems is not None:
            problems.append(msg)

    try:
        entries = _entries(local)
    except ValueError as e:
        problem(f"{e}; none of your benchmarks were loaded")
        return out
    seen: set[str] = set()
    for entry in entries:
        try:
            b = build(entry, local.name)
        except ValueError as e:
            problem(f"{e} (skipped)")
            continue
        if b.name in seen:
            problem(f"{local.name}: duplicate benchmark name {b.name!r} (the second one is skipped)")
            continue
        seen.add(b.name)
        if b.name in out:
            problem(f"{local.name}: your {b.name!r} replaces the built-in benchmark of that name; "
                    f"rename yours to use both")
        b.local = True
        out[b.name] = b
    return out


@cache
def catalogue() -> dict[str, Benchmark]:
    problems: list[str] = []
    out = load_catalogue(CATALOGUE_FILE, LOCAL_CATALOGUE, problems)
    PROBLEMS[:] = problems
    return out


def reload() -> None:
    """Forget the cached catalogue (after inventory/benchmarks.yaml changed)."""
    catalogue.cache_clear()


# ------------------------------------------------------------------ your own catalogue
def local_entries() -> list[dict]:
    return _entries(LOCAL_CATALOGUE)


def save_local(entry: dict, replace: str | None = None) -> Benchmark:
    """Add an entry to inventory/benchmarks.yaml, or replace the one named `replace`.
    Validated first; nothing is written if it is invalid or its name is taken."""
    current = local_entries()
    entries = [e for e in current if not (isinstance(e, dict) and e.get("name") == replace)]
    if replace and len(entries) == len(current):
        raise ValueError(f"{replace!r} is not one of your benchmarks")
    taken = ({e["name"] for e in _entries(CATALOGUE_FILE)}
             | {e.get("name") for e in entries if isinstance(e, dict)})
    if isinstance(entry, dict) and entry.get("name") in taken:
        raise ValueError(f"a benchmark named {entry['name']!r} already exists")
    bench = build(entry, LOCAL_CATALOGUE.name)
    _write_local([*entries, entry])
    return bench


def delete_local(name: str) -> bool:
    entries = local_entries()
    kept = [e for e in entries if not (isinstance(e, dict) and e.get("name") == name)]
    if len(kept) == len(entries):
        return False
    _write_local(kept)
    return True


def _write_local(entries: list[dict]) -> None:
    LOCAL_CATALOGUE.parent.mkdir(parents=True, exist_ok=True)
    tmp = LOCAL_CATALOGUE.with_suffix(".tmp")
    tmp.write_text(LOCAL_HEADER + yaml.safe_dump({"benchmarks": entries}, sort_keys=False,
                                                 allow_unicode=True))
    os.replace(tmp, LOCAL_CATALOGUE)
    reload()


def get(name: str) -> Benchmark:
    try:
        return catalogue()[name]
    except KeyError:
        raise KeyError(f"unknown benchmark {name!r}; known: {', '.join(catalogue())}") from None
