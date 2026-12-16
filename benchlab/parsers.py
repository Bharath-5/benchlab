"""Declarative result parsers.

A benchmark picks a parser *strategy* and describes its output format as data, so adding a
benchmark rarely needs new parsing code:

    RegexParser   text logs (glmark2, Unigine, most CLI tools)
    JsonParser    JSON result files (dotted paths, e.g. "results.0.fps")
    XmlParser     XML result files (ElementTree XPath, e.g. 3DMark --export result.xml)
    MultiParser   several parsers over the same text, merged in order

All parsers are pure: text in, ordered {metric: float} out. That keeps them unit-testable
against stored sample logs with no hardware.
"""
from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from typing import Protocol

Metrics = dict[str, float]


class Parser(Protocol):
    def parse(self, text: str) -> Metrics: ...


def _norm(name: str) -> str:
    return " ".join(name.split())


def _num(v) -> float | None:
    try:
        return float(str(v).strip().replace(",", ""))
    except (TypeError, ValueError):
        return None


@dataclass
class Rule:
    """One regex; every match yields one metric per entry in `metrics`.

    metrics maps a name template (formatted with the match's named groups) to the group
    holding the number, e.g. {"{scene} {opts} FPS": "fps"}.
    """
    pattern: str
    metrics: dict[str, str]
    flags: int = re.M

    def __post_init__(self):
        self._re = re.compile(self.pattern, self.flags)


@dataclass
class RegexParser:
    rules: list[Rule] = field(default_factory=list)

    def parse(self, text: str) -> Metrics:
        out: Metrics = {}
        for rule in self.rules:
            for m in rule._re.finditer(text):
                groups = {k: (v or "").strip() for k, v in m.groupdict().items()}
                for template, group in rule.metrics.items():
                    if (val := _num(m[group])) is not None:
                        out[_norm(template.format(**groups))] = val
        return out


@dataclass
class JsonParser:
    """paths maps metric name -> dotted path; integer parts index lists."""
    paths: dict[str, str]

    def parse(self, text: str) -> Metrics:
        try:
            doc = json.loads(text)
        except json.JSONDecodeError:
            return {}
        out: Metrics = {}
        for name, path in self.paths.items():
            node = doc
            try:
                for part in path.split("."):
                    node = node[int(part)] if isinstance(node, list) else node[part]
            except (KeyError, IndexError, ValueError, TypeError):
                continue
            if (val := _num(node)) is not None:
                out[name] = val
        return out


@dataclass
class XmlParser:
    """xpaths maps metric name -> ElementTree XPath. Use "path/@attr" for attributes."""
    xpaths: dict[str, str]

    def parse(self, text: str) -> Metrics:
        try:
            root = ET.fromstring(text)
        except ET.ParseError:
            return {}
        out: Metrics = {}
        for name, xp in self.xpaths.items():
            path, _, attr = xp.partition("/@")
            el = root if path in ("", ".") else root.find(path)
            if el is None:
                continue
            raw = el.get(attr) if attr else el.text
            if (val := _num(raw)) is not None:
                out[name] = val
        return out


@dataclass
class MultiParser:
    parsers: list[Parser]

    def parse(self, text: str) -> Metrics:
        out: Metrics = {}
        for p in self.parsers:
            out.update(p.parse(text))
        return out
