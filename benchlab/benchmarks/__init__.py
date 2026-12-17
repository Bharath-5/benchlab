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
A name may appear in only one of them.
"""
from __future__ import annotations

import importlib
import os
import pkgutil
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
    if suite not in SUITES:
        raise ValueError(f"{source}: benchmark {name!r} uses unknown suite {suite!r} "
                         f"(registered: {', '.join(SUITES)})")
    try:
        return SUITES[suite](name, **(entry.get("options") or {}))
    except TypeError as e:                          # unknown or missing option
        raise ValueError(f"{source}: {name}: {e}") from None


def _entries(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return (yaml.safe_load(path.read_text()) or {}).get("benchmarks") or []


def load_catalogue(path: Path = CATALOGUE_FILE, local: Path | None = None) -> dict[str, Benchmark]:
    out: dict[str, Benchmark] = {}
    for f in [path, *([local] if local else [])]:
        for entry in _entries(f):
            b = build(entry, f.name)
            if b.name in out:
                raise ValueError(f"{f.name}: duplicate benchmark name {b.name!r}")
            b.local = f == local
            out[b.name] = b
    return out


@cache
def catalogue() -> dict[str, Benchmark]:
    return load_catalogue(CATALOGUE_FILE, LOCAL_CATALOGUE)


def reload() -> None:
    """Forget the cached catalogue (after inventory/benchmarks.yaml changed)."""
    catalogue.cache_clear()


# ------------------------------------------------------------------ your own catalogue
def local_entries() -> list[dict]:
    return _entries(LOCAL_CATALOGUE)


def save_local(entry: dict, replace: str | None = None) -> Benchmark:
    """Add an entry to inventory/benchmarks.yaml, or replace the one named `replace`.
    Validated first; nothing is written if it is invalid or its name is taken."""
    entries = [e for e in local_entries() if e.get("name") != replace]
    if replace and len(entries) == len(local_entries()):
        raise ValueError(f"{replace!r} is not one of your benchmarks")
    taken = {e["name"] for e in _entries(CATALOGUE_FILE)} | {e.get("name") for e in entries}
    if isinstance(entry, dict) and entry.get("name") in taken:
        raise ValueError(f"a benchmark named {entry['name']!r} already exists")
    bench = build(entry, LOCAL_CATALOGUE.name)
    _write_local([*entries, entry])
    return bench


def delete_local(name: str) -> bool:
    entries = local_entries()
    kept = [e for e in entries if e.get("name") != name]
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
