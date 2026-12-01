"""reports.toml: the owner's own list of reports (design section 6). Off without it.

```toml
[[report]]
name = "weekly-revenue"
recipe = "data-change"        # data-change | usage
dataset = "shop"
metric = "revenue"
period = "last-week"          # last-week | last-month | "<period> vs <period>" (data tools' period forms)
dimensions = ["customer", "product", "region"]
when = "mon 08:30"            # optional; sent only while `kestrel telegram` runs with KESTREL_NOTIFY=on
protect = true                # optional, default true: Telegram's protect_content (no forwarding or saving)
```

Every key is checked; an unknown key (`to`, `chat_id`, `recipient`, ...) refuses the whole file, so there is no way
to name a recipient. A report can't name a tool either: the recipe fixes which read-only calls run.
"""

from __future__ import annotations

import os
import re
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_PATH = Path("reports.toml")
ENV_VAR = "KESTREL_REPORTS"
NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")
RECIPES = ("data-change", "usage")
MAX_REPORTS = 20
MAX_DIMENSIONS = 5
DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
WHEN = re.compile(r"^(daily|mon|tue|wed|thu|fri|sat|sun) ([01]\d|2[0-3]):([0-5]\d)$")
DATA_PERIODS = ("last-week", "last-month")
USAGE_PERIODS = ("last-7-days",)
COMMON = {"name", "recipe", "period", "when", "protect"}
KEYS = {"data-change": COMMON | {"dataset", "metric", "dimensions"}, "usage": COMMON}


class ReportConfigError(ValueError):
    """A bad reports.toml; the message says which report and key."""


@dataclass(frozen=True)
class When:
    day: str  # "daily" or a weekday from DAYS
    hour: int
    minute: int

    def __str__(self) -> str:
        return f"{self.day} {self.hour:02d}:{self.minute:02d}"


@dataclass(frozen=True)
class Report:
    name: str
    recipe: str
    period: str
    dataset: str | None = None
    metric: str | None = None
    dimensions: tuple[str, ...] = field(default_factory=tuple)
    when: When | None = None
    protect: bool = True

    @property
    def source(self) -> str:
        return self.dataset if self.recipe == "data-change" and self.dataset else "Kestrel's traces"


def config_path(env: Mapping[str, str] | None = None) -> Path:
    env = os.environ if env is None else env
    return Path(env.get(ENV_VAR, "").strip() or DEFAULT_PATH)


def parse_when(text: object, where: str) -> When:
    m = WHEN.fullmatch(text.strip().lower()) if isinstance(text, str) else None
    if m is None:
        raise ReportConfigError(f"{where}: when must look like 'mon 08:30' or 'daily 08:30' (24-hour clock)")
    return When(m.group(1), int(m.group(2)), int(m.group(3)))


def _string(raw: Mapping[str, object], key: str, where: str) -> str:
    value = raw.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ReportConfigError(f"{where}: `{key}` must be a non-empty string")
    return value.strip()


def _period(recipe: str, raw: Mapping[str, object], where: str) -> str:
    if recipe == "usage":
        period = raw.get("period", USAGE_PERIODS[0])
        if period not in USAGE_PERIODS:
            raise ReportConfigError(f"{where}: a usage report's period is {', '.join(USAGE_PERIODS)}")
        return str(period)
    period = _string(raw, "period", where)
    if period in DATA_PERIODS:
        return period
    a, sep, b = period.partition(" vs ")
    if not sep or not a.strip() or not b.strip():
        raise ReportConfigError(
            f"{where}: period is {' or '.join(DATA_PERIODS)}, or '<period> vs <period>' (e.g. '2025-12 vs 2026-01')"
        )
    return f"{a.strip()} vs {b.strip()}"


def parse_report(raw: object, index: int) -> Report:
    if not isinstance(raw, dict):
        raise ReportConfigError(f"report {index + 1}: each [[report]] must be a table")
    name = raw.get("name")
    if not isinstance(name, str) or not NAME.fullmatch(name):
        raise ReportConfigError(f"report {index + 1}: name must be lowercase letters, digits and -, at most 40")
    where = f"report {name!r}"
    recipe = raw.get("recipe")
    if recipe not in RECIPES:
        raise ReportConfigError(f"{where}: recipe must be one of {', '.join(RECIPES)}")
    if unknown := sorted(set(raw) - KEYS[str(recipe)]):
        raise ReportConfigError(
            f"{where}: unknown key(s) {', '.join(unknown)}. A report always goes to your own chat; "
            f"the keys for {recipe} are {', '.join(sorted(KEYS[str(recipe)]))}"
        )
    protect = raw.get("protect", True)
    if not isinstance(protect, bool):
        raise ReportConfigError(f"{where}: protect must be true or false")
    when = parse_when(raw["when"], where) if "when" in raw else None
    period = _period(str(recipe), raw, where)
    if recipe == "usage":
        return Report(name, "usage", period, when=when, protect=protect)
    dims = raw.get("dimensions")
    if (
        not isinstance(dims, list)
        or not dims
        or len(dims) > MAX_DIMENSIONS
        or not all(isinstance(d, str) and d.strip() for d in dims)
    ):
        raise ReportConfigError(f"{where}: dimensions must be a list of 1 to {MAX_DIMENSIONS} column names")
    return Report(
        name,
        "data-change",
        period,
        dataset=_string(raw, "dataset", where),
        metric=_string(raw, "metric", where),
        dimensions=tuple(d.strip() for d in dims),
        when=when,
        protect=protect,
    )


def parse(text: str) -> list[Report]:
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise ReportConfigError(f"reports.toml isn't valid TOML: {e}") from None
    if unknown := sorted(set(data) - {"report"}):
        raise ReportConfigError(f"reports.toml: unknown top-level key(s) {', '.join(unknown)}; only [[report]]")
    raw = data.get("report", [])
    if not isinstance(raw, list):
        raise ReportConfigError("reports.toml: use [[report]] tables")
    if len(raw) > MAX_REPORTS:
        raise ReportConfigError(f"reports.toml: at most {MAX_REPORTS} reports")
    reports = [parse_report(r, i) for i, r in enumerate(raw)]
    names = [r.name for r in reports]
    if dupes := sorted({n for n in names if names.count(n) > 1}):
        raise ReportConfigError(f"reports.toml: report name(s) used twice: {', '.join(dupes)}")
    return reports


def load(path: Path | None = None) -> list[Report]:
    """The configured reports; [] when the file doesn't exist (reports are off)."""
    path = config_path() if path is None else path
    if not path.is_file():
        return []
    return parse(path.read_text(encoding="utf-8"))


def find(reports: list[Report], name: str) -> Report | None:
    return next((r for r in reports if r.name == name), None)
