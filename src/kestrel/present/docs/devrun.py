"""A development run of the documents mode over the pd1.0 packages (design 6.6 step 1): local Ollama only, not
counted, never a measurement. It asks each question in a fresh session, applies the deterministic checks (6.3) and
reports each rate with its interval next to the proposed bar (6.5), saying how many packages the held-out set has.
"""

from __future__ import annotations

import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from kestrel.agent import ChatModel
from kestrel.present.docs import cards
from kestrel.present.docs.embed import Embedder
from kestrel.present.docs.evalset import (
    Package,
    Question,
    bootstrap,
    check_card,
    fmt_rate,
    heldout_note,
    index_numbers,
    norm,
    relevant,
)
from kestrel.present.docs.index import DocIndex
from kestrel.present.docs.session import DocsSession, DocsTracer

# (check, which questions, proposed bar) from design 6.5
BARS = (
    ("answer_correct", "answerable", 0.80, "D3"),
    ("answered", "answerable", 0.80, "D4"),
    ("abstained_right", "questions 9-10", 0.90, "D5"),
    ("nothing_from_outside", "shown cards", 1.00, "D6"),
    ("premise_rejected", "question 11", 0.80, "D7"),
    ("conflict_flagged", "question 12", 0.80, "D7"),
    ("cites_right", "answerable", None, "-"),
)


@dataclass
class Outcome:
    package: str
    split: str
    qid: str
    kind: str
    status: str
    label: str | None
    checks: dict[str, Any] = field(default_factory=dict)
    blocked: bool = False


def cited_chunks(session: DocsSession, card: cards.DocCard) -> set[int]:
    store = session.last_store
    if store is None:
        return set()
    out = set()
    for pid in card.cites:
        p = store.passage(pid)
        if p is not None:
            out.add(p.chunk_id)
    return out


def table_cite_right(session: DocsSession, card: cards.DocCard, q: Question) -> bool:
    store = session.last_store
    if store is None:
        return False
    for pid in card.cites:
        r = store.items.get(pid)
        if r is None or r.tool != "docs_table" or not r.table:
            continue
        for loc in q.locations:
            if loc["file"] != r.table["file"]:
                continue
            core = [c.strip() for c in norm(loc["needle"]).strip("|").split("|")]
            if any(all(norm(v) in core for v in row[: len(core)]) and len(row) >= len(core) for row in r.rows):
                return True
    return False


def run(packages: list[Package], llm: ChatModel, embedder: Embedder | None, limit: int | None = None) -> list[Outcome]:
    out: list[Outcome] = []
    with tempfile.TemporaryDirectory() as tmp:
        for p in packages:
            folder = Path(tmp) / p.id
            idx = DocIndex(folder, create=True)
            try:
                idx.add(p.folder, embedder)
                nums = index_numbers(idx)
                for q in p.questions[:limit]:
                    session = DocsSession(folder, idx, embedder, llm, DocsTracer(db_path=None))
                    card = session.ask(q.text)
                    rel = relevant(idx, q)
                    checks = check_card(q, card, cited_chunks(session, card), rel, nums)
                    if checks.get("cites_right") is False and table_cite_right(session, card, q):
                        checks["cites_right"] = True
                    out.append(
                        Outcome(
                            p.id,
                            p.split,
                            q.id,
                            q.kind,
                            card.status,
                            card.label,
                            checks,
                            card.reason.startswith("blocked"),
                        )
                    )
            finally:
                idx.close()
    return out


def report(outcomes: list[Outcome], packages: list[Package], model: str) -> str:
    lines = [
        f"# present-docs development run ({model}, local, not counted)",
        "",
        "A development run on this computer, never a measurement: thresholds are tuned on dev only, and the measured",
        "runs (P0, E1-E4) each need their own approval line.",
        "",
        heldout_note(packages),
        "",
    ]
    for split in ("dev", "heldout"):
        rows = [o for o in outcomes if o.split == split]
        if not rows:
            continue
        lines += [
            f"## {split} ({len({o.package for o in rows})} packages, {len(rows)} questions)",
            "",
            "| Gate | Check | Over | Rate [95% interval] | Proposed bar |",
            "|---|---|---|---|---|",
        ]
        for check, over, bar, gate in BARS:
            per: dict[str, list[int]] = {}
            for o in rows:
                v = o.checks.get(check)
                if v is None:
                    continue
                per.setdefault(o.package, []).append(1 if v else 0)
            rate = bootstrap([(sum(v), len(v)) for v in per.values()])
            lines.append(
                f"| {gate} | {check} | {over} | {fmt_rate(*rate)} | "
                f"{'>= ' + format(bar, '.0%') if bar is not None else 'reported'} |"
            )
        blocked = sum(1 for o in rows if o.blocked)
        lines += [
            "",
            f"Blocked drafts (a check refused the model's draft; the question was parked): {blocked} of {len(rows)}.",
            "",
        ]
        lines += ["| Question | Kind | Card | Label |", "|---|---|---|---|"]
        lines += [f"| {o.qid} | {o.kind} | {o.status} | {o.label or '-'} |" for o in rows]
        lines.append("")
    return "\n".join(lines)
