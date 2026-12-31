"""Documents cards, written by code (design 3.2-3.6).

The model drafts `answer`, `cites`, `quote` and `status`. Code checks every cite is a stamped passage of this run or
sheet, the quote is verbatim in a cited passage (whitespace and case normalised, at most 40 words), and every number
on the answer is written in what the card cites (number-check-docs-1). A draft that fails is blocked, never edited.
Code writes the citation text from the stored locator, the label from retrieval and coverage, the conflict card when
passages disagree, and "Not in your materials." when nothing answers.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Any

from kestrel.numbers import Number, _matches, answer_numbers
from kestrel.present.docs import MEDIUM_COVERAGE, QUOTE_WORDS
from kestrel.present.docs.search import contains, key_terms, named_terms
from kestrel.present.docs.tools import DocResult, Passage

ANSWERED, NEEDS_CHECKING, CONFLICT, NOT_FOUND, PARKED = "answered", "needs checking", "conflict", "not found", "parked"
NOT_IN_MATERIALS = "Not in your materials."
_CURRENCY = re.compile(r"[$€£]\s*$")


@dataclass
class Draft:
    status: str  # answer | not_found | invalid
    answer: str = ""
    cites: list[str] = field(default_factory=list)
    quote: str = ""
    raw: str = ""

    @classmethod
    def from_json(cls, data: Any, raw: str = "") -> Draft:
        if not isinstance(data, dict):
            return cls("invalid", raw=raw)
        status = str(data.get("status") or "answer").strip().lower()
        if status in ("not_found", "not found", "notfound"):
            return cls("not_found", raw=raw)
        cites = data.get("cites") or []
        if isinstance(cites, str):
            cites = [cites]
        return cls(
            "answer",
            str(data.get("answer") or "").strip()[:600],
            [str(c).strip() for c in cites if str(c).strip()][:6],
            str(data.get("quote") or "").strip(),
            raw,
        )


@dataclass
class DocCard:
    question: str
    status: str
    label: str | None = None  # high | medium | low | conflict | None
    answer: str = ""
    quote: str = ""
    citations: list[str] = field(default_factory=list)
    conflicts: list[str] = field(default_factory=list)  # "12.1% in results.csv, table, rows 1-20 (2026-12-01)"
    closest: list[str] = field(default_factory=list)
    reason: str = ""
    cites: list[str] = field(default_factory=list)  # passage ids, for the eval's checks
    prepared_for: str | None = None

    def to_json(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_json(cls, d: dict[str, Any]) -> DocCard:
        return cls(**{k: d[k] for k in cls.__dataclass_fields__ if k in d})

    def render(self) -> str:
        head = f"Q: {self.question}"
        if self.prepared_for:
            head += f"\n(prepared for: {self.prepared_for})"
        if self.status == NOT_FOUND:
            lines = [head, NOT_IN_MATERIALS]
            if self.closest:
                lines.append("Closest: " + "; ".join(self.closest))
            return "\n".join(lines)
        if self.status == PARKED:
            return f"{head}\nParked: {self.reason}"
        label = {"conflict": "conflict, needs checking", "low": "low, needs checking"}.get(self.label or "", self.label)
        lines = [head, f"[{label}] {self.answer}"]
        if self.quote:
            lines.append(f'Quote: "{self.quote}"')
        lines += [f"Source: {c}" for c in self.citations]
        if self.conflicts:
            lines.append("Other values in your materials:")
            lines += [f"  {c}" for c in self.conflicts]
        return "\n".join(lines)


def not_found(question: str, closest: list[Passage] | list[str], reason: str) -> DocCard:
    where = [
        c if isinstance(c, str) else f"{c.file}, {c.locator}" + (f" ({c.heading})" if c.heading else "")
        for c in closest[:3]
    ]
    return DocCard(question, NOT_FOUND, closest=where, reason=reason)


def parked(question: str, reason: str) -> DocCard:
    return DocCard(question, PARKED, reason=reason)


# --- checks -------------------------------------------------------------------------------------------------------


def _norm(text: str) -> str:
    text = text.replace("’", "'").replace("“", '"').replace("”", '"')
    return " ".join(re.sub(r"\s+", " ", text).lower().split())


def quote_ok(quote: str, passages: list[Passage]) -> bool:
    q = _norm(quote.strip().strip('"'))
    if not q or len(q.split()) > QUOTE_WORDS:
        return False
    return any(q in _norm(p.text) for p in passages)


def _unit(text: str, n: Number, start: int) -> str:
    if n.text.strip().endswith("%"):
        return "%"
    return "cur" if _CURRENCY.search(text[:start]) else ""


def _signed_numbers(text: str) -> list[tuple[float, int, str]]:
    """(signed value, stated sign, unit) for every checked number in a passage or answer (dates and years exempt)."""
    out = []
    pos = 0
    nums = answer_numbers(text)
    for n, _ in nums:
        i = text.find(n.text.strip(), pos)
        start = i if i >= 0 else pos
        pos = start + len(n.text.strip()) if i >= 0 else pos
        value = n.value if n.sign == 0 else n.sign * abs(n.value)
        out.append((value, n.sign, _unit(text, n, start)))
    return out


def supported_values(passages: list[Passage], tables: list[DocResult]) -> list[tuple[float, int, str]]:
    """What the card's numbers may match: the cited passages' numbers (never code) and the cited table rows' cells."""
    vals: list[tuple[float, int, str]] = []
    for p in passages:
        if p.kind == "code":
            continue
        vals += _signed_numbers(p.text)
    for t in tables:
        for row in t.rows:
            for cell in row:
                vals += _signed_numbers(cell)
    return vals


def number_problems(answer: str, support: list[tuple[float, int, str]]) -> list[str]:
    """number-check-docs-1 (design 3.3). Empty when every number on the answer is supported."""
    problems = []
    text = re.sub(r"(?<![\w.])[‐-–−](?=\d)", "-", answer)
    for (n, contradictory), (_, _, unit) in zip(answer_numbers(text), _signed_numbers(text), strict=True):
        if contradictory:
            problems.append(f"{n.text.strip()} has contradictory directions")
            continue
        same_unit = [v for v, _, u in support if u == unit]
        if n.sign:  # a stated direction must agree with a passage that states one (or a signed value)
            signed = [v for v, s, u in support if u == unit and (s != 0 or v < 0)]
            if not _matches(n, signed):
                problems.append(f"{n.text.strip()}: no cited passage states it with that direction")
            continue
        if not _matches(n, same_unit):
            problems.append(f"{n.text.strip()} isn't in what the card cites")
    return problems


def coverage(question: str, passages: list[Passage]) -> float:
    terms = key_terms(question)
    if not terms:
        return 1.0
    text = " ".join(p.text + " " + p.heading + " " + p.file for p in passages)
    return sum(1 for t in terms if contains(text, t)) / len(terms)


def missing_names(question: str, passages: list[Passage]) -> list[str]:
    text = " ".join(p.text + " " + p.heading + " " + p.file for p in passages)
    return [t for t in named_terms(question) if not contains(text, t)]


def label(question: str, passages: list[Passage], embeddings: bool) -> str:
    cov = coverage(question, passages)
    agree = any(
        p.rank_kw is not None and p.rank_kw <= 6 and p.rank_vec is not None and p.rank_vec <= 6 for p in passages
    )
    if cov >= 1.0 and agree and embeddings:
        return "high"
    if cov >= MEDIUM_COVERAGE and any(p.fused is not None and p.fused <= 6 for p in passages):
        return "medium"
    return "low"


def _statements(text: str) -> list[str]:
    if "|" in text:  # table rows
        return [line for line in text.splitlines() if line.startswith("|")]
    return [s for s in re.split(r"(?<=[.!?;])\s+|\n", text) if s.strip()]


def conflicts(question: str, answer: str, cited: list[Passage], seen: list[Passage]) -> list[str]:
    """conflict-docs-2 (design 3.6): another statement about the same thing in a passage of this run, in another chunk,
    giving a value in the answer's unit that isn't among the answer's values. The same thing: every named term of the
    question, and at least half of its other words (all of them when the question names nothing); years and bare
    numbers aren't topic words."""
    names = named_terms(question)
    others = [t for t in key_terms(question) if t not in names and not re.fullmatch(r"[\d.,]+%?", t)]
    need = len(others) if not names else (len(others) + 1) // 2
    mine = [(v, u) for v, _, u in _signed_numbers(answer)]
    if not mine:
        return []
    units = {u for _, u in mine}
    cited_ids = {p.chunk_id for p in cited}
    out: list[str] = []
    for p in seen:
        if p.kind == "code" or p.chunk_id in cited_ids:
            continue
        for s in _statements(p.text):
            hay = s + " " + p.heading
            if not all(contains(hay, t) for t in names) or sum(contains(hay, t) for t in others) < need:
                continue
            for v, _, u in _signed_numbers(s):
                if u not in units:
                    continue
                if any(_close(v, m) for m, mu in mine if mu == u):
                    continue
                shown = f"{_fmt(v)}{'%' if u == '%' else ''} in {p.citation()}"
                if shown not in out:
                    out.append(shown)
    return out[:4]


def _close(a: float, b: float) -> bool:
    """The same figure at a shown precision (12.4 and 12.41), not a different one (12.4 and 12.1)."""
    return abs(abs(a) - abs(b)) <= max(0.051, 0.001 * max(abs(a), abs(b)))


def _fmt(v: float) -> str:
    return f"{v:,.2f}".rstrip("0").rstrip(".")


def build(
    question: str,
    draft: Draft,
    items: dict[str, DocResult],
    embeddings: bool,
    closest: list[Passage] | None = None,
) -> DocCard:
    """The card for a draft, or the reason it's blocked (status needs checking with no answer: the caller parks)."""
    passages = {pid: p for r in items.values() for pid, p in r.passages.items()}
    seen = list(passages.values())
    if draft.status == "not_found":
        return not_found(question, closest or [], "the model found no answer in the passages")
    if draft.status != "answer" or not draft.answer:
        return parked(question, "the draft wasn't valid JSON with an answer")
    cited_p = [passages[c] for c in draft.cites if c in passages]
    cited_t = [items[c] for c in draft.cites if c in items and items[c].tool == "docs_table"]
    unknown = [c for c in draft.cites if c not in passages and not (c in items and items[c].tool == "docs_table")]
    if not draft.cites or unknown:
        return parked(question, f"blocked: cites {unknown or 'nothing'}, not a passage of this run")
    table_passages = [
        Passage(
            f"{t.id}",
            -1,
            str(t.table and t.table["file"]),
            str(t.table and t.table["date"]),
            "table_rows",
            str(t.table and t.table["where"]),
            "",
            "\n".join(" | ".join(r) for r in t.rows),
        )
        for t in cited_t
    ]
    if draft.quote and not quote_ok(draft.quote, cited_p + table_passages):
        return parked(question, "blocked: the quote isn't word for word in a cited passage (or over 40 words)")
    if problems := number_problems(draft.answer, supported_values(cited_p, cited_t)):
        return parked(question, "blocked: " + "; ".join(problems))
    if missing := missing_names(question, cited_p + table_passages):
        return not_found(question, closest or cited_p, f"the cited passages don't mention {', '.join(missing)}")
    citations = [p.citation() for p in cited_p] + [
        f"{t.table['file']}, {t.table['where']}, table rows ({t.table['date']})" for t in cited_t if t.table
    ]
    other = conflicts(question, draft.answer, cited_p, seen)
    if other:
        return DocCard(question, CONFLICT, "conflict", draft.answer, draft.quote, citations, other, cites=draft.cites)
    lab = label(question, cited_p, embeddings) if cited_p else ("medium" if cited_t else "low")
    status = ANSWERED if lab in ("high", "medium") else NEEDS_CHECKING
    return DocCard(question, status, lab, draft.answer, draft.quote, citations, cites=draft.cites)
