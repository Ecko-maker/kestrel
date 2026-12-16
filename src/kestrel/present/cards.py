"""Cards: the confidence label, the number check and the card itself, all written by code
(docs/presentation-copilot-design.md sections 4 and 5.3).

The model drafts; code decides. A draft names a kind, a candidate and an evidence id, and may add a short note.
The label comes from the stored tool result, never from the model. The note's numbers must match values the cited
analysis evidence printed, sign included; a note that fails is blocked (dropped, never edited) and the card becomes
"needs checking". The direction word ("fell", "rose") is written by code from the tool's sign.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Any

from kestrel.numbers import _matches, answer_numbers, numbers_in
from kestrel.present.profile import ANALYSIS, Evidence

NUMBER_CHECK = (
    "present-1: analysis results only (compare_periods, decompose_change, detect_anomalies) from the cited evidence; "
    "describe_dataset row counts only; never read_file, the brief, the question or a query; signs and directions match"
)
CARD_FORMAT = "present-card-1"
LABELS = ("high", "medium", "low")
NOISE_Z = 2.0
KINDS = ("cause", "red_herring", "noise", "fact", "claim", "other")

ANSWERED, NEEDS_CHECKING, FACT, PARKED = "answered", "needs checking", "fact", "parked"
NOT_SUPPORTED = "The data doesn't support {x} as the cause."
NOISE_OUTSIDE = "The change is outside normal variation (z {z})."
NOISE_INSIDE = "The change is not distinguishable from normal variation (z {z})."
NOISE_UNKNOWN = "There's too little history to tell this change from normal variation."


# --- reading stored results -------------------------------------------------------------------------------------


def _cells(line: str) -> list[str]:
    return [c.strip() for c in line.strip().strip("|").split("|")]


@dataclass(frozen=True)
class Candidate:
    name: str  # as printed, e.g. "customer = Northwind" or "price"
    value: str  # without "dim = "
    contribution: str
    share: str
    z: str
    label: str


def candidates(result: str) -> list[Candidate]:
    """A decompose_change result's candidate rows."""
    out = []
    for line in result.splitlines():
        if not line.startswith("| "):
            continue
        cells = _cells(line)
        if len(cells) == 7 and cells[5] in LABELS:
            out.append(Candidate(cells[0], cells[0].split(" = ", 1)[-1], cells[1], cells[2], cells[3], cells[5]))
    return out


_GAP = re.compile(r"^Gap from expected: (-?[\d,]+\.\d+) \(([^)]*)\); z (n/a|-?\d+\.\d)", re.MULTILINE)
_TOTAL = re.compile(r"^Total: period_a (-?[\d,.]+); period_b (-?[\d,.]+); change (-?[\d,.]+) \(([^)]*)\)", re.MULTILINE)
_HEAD = re.compile(r"\A\[[PL]-E\d+\] data__compare_periods\n(\w+): period_a (.+?), period_b (.+?)$", re.MULTILINE)


def total_z(result: str) -> float | None:
    """The total's z from a compare_periods or decompose_change result (None: n/a or not printed)."""
    m = _GAP.search(result)
    return None if not m or m.group(3) == "n/a" else float(m.group(3))


@dataclass(frozen=True)
class Totals:
    metric: str
    period_a: str
    period_b: str
    base: str
    actual: str
    change: str
    pct: str


def totals(result: str) -> Totals | None:
    """A compare_periods result's totals line."""
    h, m = _HEAD.search(result), _TOTAL.search(result)
    if not h or not m:
        return None
    return Totals(h.group(1), h.group(2), h.group(3), m.group(1), m.group(2), m.group(3), m.group(4))


# --- the number check -------------------------------------------------------------------------------------------


def _structure_values(result: str) -> list[float]:
    """describe_dataset: the row counts of its first table only, never its text cells."""
    values: list[float] = []
    lines = result.splitlines()
    for i, line in enumerate(lines):
        if line.startswith("| table | rows |"):
            for row in lines[i + 2 :]:
                if not row.startswith("| "):
                    break
                cells = _cells(row)
                if len(cells) == 3:
                    values += [n.value for n in numbers_in(cells[1])]
            break
    return values


def supported_values(evidence: list[Evidence]) -> list[float]:
    """The values a card's numbers may match: printed by the cited analysis results (stamp line excluded)."""
    values: list[float] = []
    for ev in evidence:
        body = ev.result.split("\n", 1)[1] if "\n" in ev.result else ""
        if ev.tool in ANALYSIS:
            values += [n.value for n in numbers_in(body)]
        elif ev.tool == "describe_dataset":
            values += _structure_values(ev.result)
    return values


def unmatched_numbers(text: str, evidence: list[Evidence]) -> list[str]:
    """Numbers in text that the cited analysis evidence didn't print with that sign (or whose stated directions
    contradict each other). Fixed exemptions only: dates, years, evidence ids, list numbers."""
    values = supported_values(evidence)
    return [n.text.strip() for n, contradicts in answer_numbers(text) if contradicts or not _matches(n, values)]


# --- the card ---------------------------------------------------------------------------------------------------


@dataclass
class Draft:
    """What the model proposes for one question. Only these fields are read."""

    kind: str = "other"
    candidate: str = ""
    evidence: list[str] = field(default_factory=list)
    note: str = ""
    raw: str = ""  # the model's text for this draft, for the raw-draft number check

    @classmethod
    def from_json(cls, d: Any, raw: str = "") -> Draft:
        if not isinstance(d, dict):
            return cls(raw=raw)
        ev = d.get("evidence") or []
        ev = [ev] if isinstance(ev, str) else [str(e) for e in ev if isinstance(e, str | int)]
        kind = str(d.get("kind") or "other").strip().lower().replace("-", "_").replace(" ", "_")
        return cls(
            kind if kind in KINDS else "other",
            str(d.get("candidate") or "").strip(),
            [e.strip() for e in ev][:5],
            str(d.get("note") or "").strip()[:400],
            raw,
        )


@dataclass
class Card:
    question: str
    status: str  # answered | needs checking | fact | parked
    label: str | None  # high | medium | low, from the tool; None when no label is stored
    lines: list[str]  # written by code from the evidence
    note: str  # the model's sentence, shown only if it passed the number check
    evidence: list[dict[str, str]]  # [{"id", "tool", "sha256"}]
    checks: dict[str, bool]
    kind: str = "other"
    reason: str = ""  # why it needs checking or was parked
    raw_numbers_ok: bool = True  # the raw draft's own number check, reported apart
    variants: list[str] = field(default_factory=list)  # other wordings the matcher compares (prep)
    prepared_for: str = ""  # live: the sheet question a prepared card was matched to

    def to_json(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_json(cls, d: dict[str, Any]) -> Card:
        return cls(**{k: d[k] for k in cls.__dataclass_fields__ if k in d})

    def render(self) -> str:
        label = f" ({self.label})" if self.label else ""
        out = [f"{self.question}    {self.status.upper()}{label}"]
        if self.prepared_for and self.prepared_for != self.question:
            out.append(f"    Prepared for: {self.prepared_for}")
        out += [f"    {line}" for line in self.lines]
        if self.note:
            out.append(f"    {self.note}")
        if self.reason and self.status != ANSWERED:
            out.append(f"    Why: {self.reason}")
        if self.evidence:
            out.append("    Evidence: " + ", ".join(f"{e['id']} {e['tool']}" for e in self.evidence))
        return "\n".join(out)


def _direction(change: str) -> str:
    return "fell" if change.lstrip().startswith("-") else "rose"


def _unsigned(number: str) -> str:
    return number.lstrip("-+")


def size_line(t: Totals) -> str:
    """'<metric> fell 12,345.00 (-8.1%) from period_a (A) to period_b (B).' The direction word is the tool's sign."""
    return (
        f"{t.metric} {_direction(t.change)} {_unsigned(t.change)} ({t.pct}) from period_a ({t.period_a}) to "
        f"period_b ({t.period_b})."
    )


def _find(store: dict[str, Evidence], ids: list[str], tool: str) -> list[Evidence]:
    return [store[i] for i in ids if i in store and store[i].tool == tool]


def _candidate_in(evs: list[Evidence], name: str) -> tuple[Evidence, Candidate] | None:
    want = name.strip().lower()
    if not want:
        return None
    for ev in evs:
        for c in candidates(ev.result):
            if want in (c.value.lower(), c.name.lower()):
                return ev, c
    return None


def build(
    question: str,
    draft: Draft,
    store: dict[str, Evidence],
    *,
    kind: str | None = None,
    candidate: str | None = None,
    fallback: list[str] | None = None,
) -> Card:
    """The card for one question. kind/candidate: fixed by code for a slot (the model's are ignored then).
    fallback: evidence ids code may use when the draft cites none of the right kind (the pack's own results)."""
    kind = kind or draft.kind
    name = candidate if candidate is not None else draft.candidate
    cited = [i for i in draft.evidence if i in store]
    pool = cited + [i for i in (fallback or []) if i not in cited]
    checks = {"grounded": bool(cited) and len(cited) == len(draft.evidence)}
    card = Card(question, NEEDS_CHECKING, None, [], "", [], checks, kind)

    def use(*evs: Evidence) -> None:
        for ev in evs:
            if ev.id not in [e["id"] for e in card.evidence]:
                card.evidence.append({"id": ev.id, "tool": ev.tool, "sha256": ev.sha256})

    if kind in ("cause", "red_herring", "claim"):
        hit = _candidate_in(_find(store, pool, "decompose_change"), name)
        if hit is None:
            card.reason = (
                f"{name!r} isn't a candidate in the cited decompose_change evidence"
                if name
                else "the draft names no candidate from decompose_change evidence"
            )
        else:
            ev, c = hit
            use(ev)
            card.label = c.label
            card.lines.append(
                f"{c.name}: contribution {c.contribution}, {c.share} of the gap, effect size z {c.z}, "
                f"confidence {c.label}."
            )
            if kind == "red_herring" and c.label == "low":
                card.lines.insert(0, NOT_SUPPORTED.format(x=c.value))
                card.reason = f"the tools label {c.value} low"
            elif c.label in ("high", "medium"):
                card.status = ANSWERED
            else:
                card.reason = f"the tools label {c.value} low"
    elif kind == "noise":
        evs = _find(store, pool, "compare_periods") + _find(store, pool, "decompose_change")
        z = next((total_z(e.result) for e in evs if _GAP.search(e.result)), None)
        src = next((e for e in evs if _GAP.search(e.result)), None)
        if src is None:
            card.reason = "no compare_periods or decompose_change evidence with the total's z"
        else:
            use(src)
            if z is None:
                card.lines.append(NOISE_UNKNOWN)
                card.reason = "too little history for a noise estimate"
            elif abs(z) >= NOISE_Z:
                card.lines.append(NOISE_OUTSIDE.format(z=f"{z:.1f}"))
                card.status = ANSWERED
            else:  # a grounded negative: never "nothing changed" (question 2)
                card.lines.append(NOISE_INSIDE.format(z=f"{z:.1f}"))
                card.reason = f"|z| {abs(z):.1f} is under {NOISE_Z:g}"
            if (t := next((totals(e.result) for e in _find(store, pool, "compare_periods")), None)) is not None:
                card.lines.append(size_line(t))
    elif kind == "fact":
        t_ev = next((e for e in _find(store, pool, "compare_periods") if totals(e.result)), None)
        if t_ev is None:
            card.reason = "a figure is shown only if compare_periods printed it"
        else:
            use(t_ev)
            t = totals(t_ev.result)
            assert t is not None
            card.status, card.label = FACT, None
            card.lines += [f"{t.metric}: {t.period_a} {t.base}; {t.period_b} {t.actual}.", size_line(t)]
    else:
        card.status = PARKED
        card.reason = "the data tools can't answer this"

    # The note: checked against the evidence the card actually cites. Blocked, never edited.
    cited_evs = [store[e["id"]] for e in card.evidence]
    if draft.note and card.status != PARKED:
        bad = unmatched_numbers(draft.note, cited_evs)
        if bad:
            card.checks["numbers_match"] = False
            card.status = NEEDS_CHECKING if card.status == ANSWERED else card.status
            card.reason = f"the draft had numbers the cited evidence didn't print: {', '.join(bad[:5])}"
        else:
            card.checks["numbers_match"] = True
            card.note = draft.note
    else:
        card.checks["numbers_match"] = True
    if draft.raw:
        card.raw_numbers_ok = not unmatched_numbers(draft.raw, [store[i] for i in cited])
    card.checks["label_is_the_tools"] = True  # by construction: code wrote it
    return card


def parked(question: str, reason: str) -> Card:
    return Card(question, PARKED, None, [], "", [], {"grounded": False}, "other", reason)
