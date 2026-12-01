"""The two recipes (design sections 2-3): fixed read-only calls, results stored as evidence, nothing interpreted by
a model.

- data-change: `compare_periods` once, then `decompose_change` once per configured dimension, through the same
  `DataTools` code the kestrel-data server runs (read-only, locked DuckDB). Findings are the tool's own table rows:
  numbers exactly as printed, the tool's confidence label, the evidence id of the result they came from.
- usage: counts from the trace database, opened read-only (`mode=ro`): runs, tokens, list-price cost, error and
  fallback rates, approvals by decision, this window against the one before. Never a message, an answer, a tool
  argument or a result.

`RECIPE_TOOLS` is the whole list of tools a recipe can run; a test pins it to the data tools' read-only subset.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import time
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from kestrel.reports.config import Report

RECIPE_TOOLS: dict[str, tuple[str, ...]] = {"data-change": ("compare_periods", "decompose_change"), "usage": ()}
NAME_CUT = 40  # characters of a dimension value that can reach the message
LABELS = ("high", "medium", "low")
WINDOW = timedelta(days=7)
STAMP = re.compile(r"^\[E\d+\] ")


class ReportError(RuntimeError):
    """The report can't be built (no dataset, a bad period, no traces); the message says why."""


@dataclass(frozen=True)
class Evidence:
    id: str  # R-E<n>
    tool: str
    args: dict[str, Any]
    result: str  # the tool's result, re-stamped [R-E<n>]
    sha256: str

    @classmethod
    def make(cls, n: int, tool: str, args: dict[str, Any], raw: str) -> Evidence:
        result = STAMP.sub(f"[R-E{n}] ", raw, count=1)
        return cls(f"R-E{n}", tool, args, result, hashlib.sha256(result.encode("utf-8")).hexdigest())

    def json(self) -> dict[str, Any]:
        return {"id": self.id, "tool": self.tool, "args": self.args, "result": self.result, "sha256": self.sha256}


@dataclass(frozen=True)
class Change:
    metric: str
    period_a: str
    period_b: str
    base: str  # numbers as the tool printed them
    actual: str
    change: str
    pct: str
    gap: str  # from the seasonal expected value: what z measures
    gap_pct: str
    z: str
    within: bool  # the tool's own words: "within normal variation"
    no_noise: bool  # z n/a: too little history
    evidence: str


@dataclass(frozen=True)
class Finding:
    candidate: str  # raw, as the tool printed it (escaped, at most 200 characters)
    contribution: str
    share: str
    z: str
    consistent: str
    confidence: str
    score: str
    evidence: str


@dataclass
class Built:
    report: Report
    as_of: date
    change: Change | None = None
    findings: list[Finding] = field(default_factory=list)
    facts: list[tuple[str, str, str]] = field(default_factory=list)  # usage: (label, this window, the one before)
    windows: tuple[str, str] | None = None
    evidence: list[Evidence] = field(default_factory=list)


# --- data-change ----------------------------------------------------------------------------------------------


def _month_end(d: date) -> date:
    nxt = date(d.year + (d.month == 12), d.month % 12 + 1, 1)
    return nxt - timedelta(days=1)


def resolve_period(period: str, last: date) -> tuple[str, str]:
    """A configured period -> the data tools' (period_a, period_b), relative to the dataset's last day."""
    if period == "last-week":  # the last complete Monday-to-Sunday week in the data, and the week before it
        end = last if last.weekday() == 6 else last - timedelta(days=last.weekday() + 1)
        start = end - timedelta(days=6)
        a0, a1 = start - timedelta(days=7), end - timedelta(days=7)
        return f"{a0.isoformat()}..{a1.isoformat()}", f"{start.isoformat()}..{end.isoformat()}"
    if period == "last-month":  # the last complete calendar month, and the month before it
        b = last if _month_end(last) == last else date(last.year, last.month, 1) - timedelta(days=1)
        a = date(b.year, b.month, 1) - timedelta(days=1)
        return f"{a.year:04d}-{a.month:02d}", f"{b.year:04d}-{b.month:02d}"
    a_text, _, b_text = period.partition(" vs ")
    return a_text.strip(), b_text.strip()


def table_cells(line: str) -> list[str]:
    """One `| a | b |` line of the data tools' tables back into its cells, undoing en.cell's escapes."""
    inner = line[2:-2] if line.startswith("| ") and line.endswith(" |") else line
    cells, cur, i = [], [], 0
    unescape = {"n": "\n", "r": "\r", "t": "\t", "\\": "\\", "|": "|"}
    while i < len(inner):
        ch = inner[i]
        if ch == "\\" and i + 1 < len(inner):
            cur.append(unescape.get(inner[i + 1], "\\" + inner[i + 1]))
            i += 2
            continue
        if inner.startswith(" | ", i):
            cells.append("".join(cur))
            cur = []
            i += 3
            continue
        cur.append(ch)
        i += 1
    cells.append("".join(cur))
    return cells


TOTAL = re.compile(r"^Total: period_a (\S+); period_b (\S+); change (\S+) \((.+)\)$")
GAP_Z = re.compile(r"; z (\S+) \(noise from")
GAP = re.compile(r"^Gap from expected: (\S+) \((\S+) of expected\)")


def parse_change(ev: Evidence, metric: str) -> Change:
    lines = ev.result.splitlines()
    head = next((x for x in lines if x.startswith(f"{metric}: period_a ")), None)
    total = next((m for x in lines if (m := TOTAL.match(x))), None)
    gap = next((x for x in lines if x.startswith("Gap from expected: ")), None)
    sized = GAP.match(gap) if gap is not None else None
    if head is None or total is None or gap is None or sized is None:
        raise ReportError(f"{ev.id}: compare_periods printed something this recipe can't read")
    a_label, _, b_label = head.split(": period_a ", 1)[1].partition(", period_b ")
    no_noise = "z n/a" in gap
    z = "n/a" if no_noise else (m.group(1) if (m := GAP_Z.search(gap)) else "n/a")
    return Change(
        metric,
        a_label,
        b_label,
        total.group(1),
        total.group(2),
        total.group(3),
        total.group(4),
        sized.group(1),
        sized.group(2),
        z,
        "within normal variation" in gap,
        no_noise,
        ev.id,
    )


FINDING_HEADER = ["candidate", "contribution", "share of gap", "effect size z", "consistent", "confidence", "score"]


def parse_findings(ev: Evidence) -> list[Finding]:
    rows = [table_cells(x) for x in ev.result.splitlines() if x.startswith("| ")]
    if not rows or rows[0] != FINDING_HEADER:
        raise ReportError(f"{ev.id}: decompose_change printed something this recipe can't read")
    found = []
    for cells in rows[1:]:  # after the header (the |---| line doesn't start with "| ")
        if len(cells) != len(FINDING_HEADER) or cells[5] not in LABELS:
            raise ReportError(f"{ev.id}: a decompose_change row this recipe can't read")
        candidate, contribution, share, z, consistent, confidence, score = cells
        found.append(Finding(candidate, contribution, share, z, consistent, confidence, score, ev.id))
    return found


def order(findings: list[Finding]) -> list[Finding]:
    """Across several decompose_change calls, the tool's own rule (data.analysis.order): label first, then score.
    Stable, so ties keep the call order."""
    return sorted(findings, key=lambda f: (LABELS.index(f.confidence), -float(f.score)))


def dataset_range(folder: Path, dataset: str, metric: str) -> tuple[date, date]:
    from kestrel.data import engine as en
    from kestrel.data import tools as dt

    con = en.open_dataset(folder, dataset)
    try:
        return dt._day_range(con, dt._frame(con, metric))
    finally:
        con.close()


def data_change(report: Report, folder: Path, today: date) -> Built:
    from kestrel.data.engine import DataError
    from kestrel.data.tools import DataTools

    assert report.dataset is not None and report.metric is not None
    tools = DataTools(folder)
    built = Built(report, today)

    def call(tool: str, args: dict[str, Any]) -> Evidence:
        if tool not in RECIPE_TOOLS["data-change"]:
            raise AssertionError(f"recipe tried {tool}")
        try:
            raw = tools.call(tool, args)
        except DataError as e:
            raise ReportError(f"{tool}: {e}") from None
        ev = Evidence.make(len(built.evidence) + 1, f"data__{tool}", args, raw)
        built.evidence.append(ev)
        return ev

    try:
        _, last = dataset_range(folder, report.dataset, report.metric)
    except DataError as e:
        raise ReportError(str(e)) from None
    period_a, period_b = resolve_period(report.period, last)
    base = {"dataset": report.dataset, "metric": report.metric, "period_a": period_a, "period_b": period_b}
    built.change = parse_change(call("compare_periods", dict(base)), report.metric)
    found: list[Finding] = []
    for dim in report.dimensions:
        found += parse_findings(call("decompose_change", {**base, "by": dim}))
    built.findings = order(found)
    return built


# --- usage ----------------------------------------------------------------------------------------------------


def _connect_ro(db: Path) -> sqlite3.Connection:
    if not db.is_file():
        raise ReportError(f"no trace database at {db}: chat with Kestrel first")
    conn = sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def window_counts(conn: sqlite3.Connection, start: float, end: float) -> dict[str, Any]:
    """The `kestrel stats` measures over one window (start <= start_time < end). Counts only: the query never
    selects user_message, final_answer or messages."""
    rows = conn.execute(
        "SELECT trace_id, status, input_tokens, output_tokens, list_price_usd, fallback FROM traces "
        "WHERE start_time >= ? AND start_time < ?",
        (start, end),
    ).fetchall()
    approvals: dict[str, int] = {}
    for (attrs,) in conn.execute(
        "SELECT s.attributes FROM spans s JOIN traces t ON s.trace_id = t.trace_id "
        "WHERE s.name = 'approval' AND t.start_time >= ? AND t.start_time < ?",
        (start, end),
    ):
        decision = str(json.loads(attrs or "{}").get("kestrel.approval.decision") or "other")
        approvals[decision] = approvals.get(decision, 0) + 1
    n = len(rows)
    prices = [r["list_price_usd"] for r in rows if r["list_price_usd"] is not None]
    return {
        "runs": n,
        "tokens": sum((r["input_tokens"] or 0) + (r["output_tokens"] or 0) for r in rows),
        "list_price_usd": sum(prices) if prices else None,
        "priced_runs": len(prices),
        "errors": sum(r["status"] == "error" for r in rows),
        "fallbacks": sum(bool(r["fallback"]) for r in rows),
        "approvals": dict(sorted(approvals.items())),
    }


def _rate(part: int, whole: int) -> str:
    return f"{part / whole * 100:.1f}%" if whole else "none"


def _usd(x: float | None) -> str:
    return "not priced" if x is None else f"{x:,.4f} USD"


def usage_facts(this: dict[str, Any], before: dict[str, Any]) -> list[tuple[str, str, str]]:
    facts = [
        ("runs", f"{this['runs']:,}", f"{before['runs']:,}"),
        ("tokens", f"{this['tokens']:,}", f"{before['tokens']:,}"),
        ("list-price cost", _usd(this["list_price_usd"]), _usd(before["list_price_usd"])),
        ("error rate", _rate(this["errors"], this["runs"]), _rate(before["errors"], before["runs"])),
        ("fallback rate", _rate(this["fallbacks"], this["runs"]), _rate(before["fallbacks"], before["runs"])),
    ]
    for decision in sorted(set(this["approvals"]) | set(before["approvals"])):
        facts.append(
            (
                f"approvals {decision}",
                f"{this['approvals'].get(decision, 0):,}",
                f"{before['approvals'].get(decision, 0):,}",
            )
        )
    return facts


def usage(report: Report, db: Path, today: date, now: float | None = None) -> Built:
    now = time.time() if now is None else now
    span = WINDOW.total_seconds()
    with _connect_ro(db) as conn:
        this = window_counts(conn, now - span, now)
        before = window_counts(conn, now - 2 * span, now - span)
    conn.close()
    built = Built(report, today, windows=("the last 7 days", "the 7 days before"))
    built.facts = usage_facts(this, before)
    raw = "[E1] trace_stats\n" + json.dumps({"window": [now - span, now], "this": this, "before": before}, indent=1)
    built.evidence.append(Evidence.make(1, "trace_stats", {"window_days": 7}, raw))
    return built
