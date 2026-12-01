"""The brief: Markdown with a small YAML header (docs/presentation-copilot-design.md 2.1).

The brief is untrusted. Code parses and validates its header; the rest is context for the model, wrapped as
untrusted data. The dataset comes from the command line, never from the brief.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

MAX_CHARS = 8_000
MAX_CLAIMS = 10
KEYS = frozenset({"metric", "period_a", "period_b", "dimensions"})
REQUIRED = ("metric", "period_a", "period_b")
_HEADER = re.compile(r"\A---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|\Z)", re.DOTALL)
_CLAIM = re.compile(r"^[ \t]*-[ \t]*C(\d{1,2})[ \t]*:[ \t]*(.+?)[ \t]*$", re.MULTILINE)
_PERIOD = re.compile(r"^\d{4}-\d{2}(?:-\d{2})?(?:\.\.\d{4}-\d{2}-\d{2})?$")


class BriefError(ValueError):
    """The brief can't be used; the message says why (names and reasons only)."""


@dataclass(frozen=True)
class Claim:
    id: str  # "C1"
    text: str


@dataclass
class Brief:
    path: Path
    text: str  # the whole file, as read
    sha256: str
    metric: str
    period_a: str
    period_b: str
    dimensions: list[str] = field(default_factory=list)  # empty: every dimension of the metric's table
    claims: list[Claim] = field(default_factory=list)
    body: str = ""  # everything after the header

    @property
    def folder(self) -> Path:
        return self.path.parent


def parse(path: Path) -> Brief:
    """Read and parse a brief. Format errors are raised here; the dataset checks are in validate()."""
    path = Path(path)
    if not path.is_file():
        raise BriefError(f"no brief at {path}")
    raw = path.read_bytes()
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise BriefError("the brief must be UTF-8 text") from None
    if len(text) > MAX_CHARS:
        raise BriefError(f"the brief has {len(text):,} characters; at most {MAX_CHARS:,} are allowed")
    m = _HEADER.match(text)
    if not m:
        raise BriefError("the brief must start with a YAML header between two '---' lines")
    try:
        header = yaml.safe_load(m.group(1))
    except yaml.YAMLError:
        raise BriefError("the brief's header isn't valid YAML") from None
    if not isinstance(header, dict):
        raise BriefError("the brief's header must be a mapping (metric, period_a, period_b, dimensions)")
    if unknown := sorted(str(k) for k in header if k not in KEYS):
        raise BriefError(f"unknown header key(s) {unknown}; allowed: {sorted(KEYS)}")
    if missing := [k for k in REQUIRED if header.get(k) in (None, "")]:
        raise BriefError(f"the header needs {missing}")
    values: dict[str, Any] = {}
    for key in REQUIRED:
        value = header[key]
        if not isinstance(value, str | int):  # YAML reads 2025-12 as text, but be strict about anything else
            raise BriefError(f"{key} must be text")
        values[key] = str(value).strip()
    for key in ("period_a", "period_b"):
        if not _PERIOD.match(values[key]):
            raise BriefError(f"{key} must be 'YYYY-MM', 'YYYY-MM-DD' or 'YYYY-MM-DD..YYYY-MM-DD'")
    dims = header.get("dimensions") or []
    if not isinstance(dims, list) or not all(isinstance(d, str) and d.strip() for d in dims):
        raise BriefError("dimensions must be a list of column names")
    body = text[m.end() :]
    claims = [Claim(f"C{int(n)}", t) for n, t in _CLAIM.findall(body)]
    if len(claims) > MAX_CLAIMS:
        raise BriefError(f"the brief has {len(claims)} claims; at most {MAX_CLAIMS}")
    if len({c.id for c in claims}) != len(claims):
        raise BriefError("two claims have the same number")
    return Brief(
        path=path.resolve(),
        text=text,
        sha256=hashlib.sha256(raw).hexdigest(),
        metric=values["metric"],
        period_a=values["period_a"],
        period_b=values["period_b"],
        dimensions=[d.strip() for d in dims],
        claims=claims,
        body=body,
    )


def validate(brief: Brief, columns: dict[str, str], day0: Any, last: Any) -> list[str]:
    """Check the header against the dataset: columns maps name -> kind ("measure", "dimension", "date") for the
    metric's table. Returns the dimensions to analyse (the brief's, or every dimension column)."""
    from kestrel.data.engine import DataError
    from kestrel.data.tools import parse_period

    if columns.get(brief.metric) != "measure":
        measures = sorted(n for n, k in columns.items() if k == "measure")
        raise BriefError(f"metric {brief.metric!r} isn't a measure column of the dataset; measures: {measures}")
    dimensions = [n for n, k in columns.items() if k == "dimension"]
    if bad := [d for d in brief.dimensions if d not in dimensions]:
        raise BriefError(f"dimension(s) {bad} aren't dimension columns of the dataset; dimensions: {dimensions}")
    for key in ("period_a", "period_b"):
        try:
            parse_period(getattr(brief, key), day0, last)
        except DataError as e:
            raise BriefError(f"{key}: {e}") from None
    return list(brief.dimensions) or dimensions
