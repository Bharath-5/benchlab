"""Suite registry and benchmark catalogue.

    @register_suite("glmark2")
    class Glmark2(Benchmark): ...

catalogue.yaml then turns suites into named benchmarks:

    - name: glmark2-shading
      suite: glmark2
      options: {scenes: [shading]}

Every module in this package (except base) is imported on first use of the catalogue, so a
new suite file registers itself just by existing.
"""
from __future__ import annotations

import importlib
import pkgutil
from functools import cache
from pathlib import Path

import yaml

from benchlab.benchmarks.base import Benchmark

CATALOGUE_FILE = Path(__file__).with_name("catalogue.yaml")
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


def load_catalogue(path: Path = CATALOGUE_FILE) -> dict[str, Benchmark]:
    _import_suite_modules()
    data = yaml.safe_load(path.read_text()) or {}
    out: dict[str, Benchmark] = {}
    for entry in data.get("benchmarks", []):
        name, suite = entry["name"], entry["suite"]
        if suite not in SUITES:
            raise ValueError(f"{path.name}: benchmark {name!r} uses unknown suite {suite!r} "
                             f"(registered: {', '.join(SUITES)})")
        if name in out:
            raise ValueError(f"{path.name}: duplicate benchmark name {name!r}")
        out[name] = SUITES[suite](name, **entry.get("options", {}))
    return out


@cache
def catalogue() -> dict[str, Benchmark]:
    return load_catalogue()


def get(name: str) -> Benchmark:
    try:
        return catalogue()[name]
    except KeyError:
        raise KeyError(f"unknown benchmark {name!r}; known: {', '.join(catalogue())}") from None
