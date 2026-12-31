"""R0: retrieval alone, on this computer, no model calls (design 6.4; gate G-R0 in 6.5).

For every question with a planted location: is a chunk holding it in the top 6? recall@6 and MRR per question kind,
keyword alone, vector alone and fused, on dev and held-out. Plus the abstention gate's rate on questions 9-10, its
false-abstention rate on the rest, and the best similarities that a floor would be tuned on (dev only).

G-R0 (proposed in the design, frozen later with the plan): fused recall@6 on held-out answerable questions >= 90%.
"""

from __future__ import annotations

import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from kestrel.present.docs import ABSTAIN_FLOOR, TOP_EACH, K
from kestrel.present.docs.embed import Embedder, describe
from kestrel.present.docs.evalset import Package, bootstrap, fmt_rate, heldout_note, missing_locations, relevant
from kestrel.present.docs.index import DocIndex
from kestrel.present.docs.search import fts_query, search

G_R0_BAR = 0.90
METHODS = ("keyword", "vector", "fused")


@dataclass
class Row:
    package: str
    split: str
    qid: str
    kind: str
    answerable: bool
    rank: dict[str, int | None]  # method -> 1-based rank of the first relevant chunk (None: not in its list)
    abstain: bool
    best_similarity: float | None


@dataclass
class R0:
    rows: list[Row] = field(default_factory=list)
    fixture_problems: list[str] = field(default_factory=list)
    embedder: dict[str, object] | None = None


def run(packages: list[Package], embedder: Embedder | None, work: Path | None = None) -> R0:
    out = R0(embedder=describe(embedder))
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(work or tmp)
        for p in packages:
            idx = DocIndex(base / p.id, create=True)
            try:
                idx.add(p.folder, embedder)
                qvecs = embedder.embed([q.text for q in p.questions], "query") if embedder else []
                for qi, q in enumerate(p.questions):
                    out.fixture_problems += missing_locations(idx, q)
                    rel = relevant(idx, q)
                    kw = idx.keyword(fts_query(q.text), TOP_EACH)
                    qvec = qvecs[qi] if embedder else None
                    vec = [c for c, _ in idx.vector(qvec, TOP_EACH)] if qvec is not None else []
                    res = search(idx, q.text, embedder, K, qvec)
                    fused = [h.chunk.id for h in res.hits]

                    def first(ids: list[int], rel: set[int] = rel) -> int | None:
                        return next((i for i, c in enumerate(ids, 1) if c in rel), None)

                    out.rows.append(
                        Row(
                            p.id,
                            p.split,
                            q.id,
                            q.kind,
                            q.answerable,
                            {"keyword": first(kw), "vector": first(vec) if embedder else None, "fused": first(fused)},
                            res.abstain,
                            res.best_similarity,
                        )
                    )
            finally:
                idx.close()
    return out


def _per_package(rows: list[Row], hit: Callable[[Row], bool | None]) -> list[tuple[int, int]]:
    by: dict[str, list[int]] = {}
    for r in rows:
        v = hit(r)
        if v is None:
            continue
        by.setdefault(r.package, []).append(1 if v else 0)
    return [(sum(v), len(v)) for v in by.values()]


def recall(rows: list[Row], method: str) -> tuple[float, float, float]:
    def hit(r: Row) -> bool:
        rank = r.rank[method]
        return rank is not None and rank <= K

    return bootstrap(_per_package([r for r in rows if r.answerable], hit))


def mrr(rows: list[Row], method: str) -> float:
    rs = [r for r in rows if r.answerable]
    ranks = [r.rank[method] for r in rs]
    return sum(1.0 / k for k in ranks if k) / len(rs) if rs else float("nan")


def gate(r0: R0) -> tuple[str, tuple[float, float, float]]:
    held = [r for r in r0.rows if r.split == "heldout"]
    rate = recall(held, "fused")
    if not held or r0.fixture_problems:
        return "CAN'T DECIDE", rate
    return ("PASS" if rate[0] >= G_R0_BAR else "FAIL"), rate


def _embedder_text(emb: dict[str, object] | None) -> str:
    return f"{emb['name']} ({emb['digest']}, {emb['dimension']} dims)" if emb else "none (keyword only)"


def report(r0: R0, packages: list[Package]) -> str:
    verdict, rate = gate(r0)
    emb = r0.embedder
    lines = [
        "# R0: retrieval alone (present-docs pd1.0, local, no model calls)",
        "",
        f"Embedder: {_embedder_text(emb)}. "
        f"Top {K} after fusion, at most 3 a file; abstention floor {ABSTAIN_FLOOR} (not yet tuned).",
        "",
        heldout_note(packages),
        "",
        f"**G-R0** fused recall@{K}, held-out answerable questions: **{fmt_rate(*rate)}**, bar >= {G_R0_BAR:.0%}: "
        f"**{verdict}**.",
        "",
    ]
    if r0.fixture_problems:
        lines += ["**Fixture problems** (a planted location no chunk holds; G-R0 can't be decided):", ""]
        lines += [f"- {p}" for p in r0.fixture_problems] + [""]
    for split in ("dev", "heldout"):
        rows = [r for r in r0.rows if r.split == split]
        if not rows:
            continue
        lines += [
            f"## {split} ({len({r.package for r in rows})} packages)",
            "",
            f"| Method | recall@{K} [95% interval] | MRR |",
            "|---|---|---|",
        ]
        for m in METHODS:
            if m == "vector" and not emb:
                continue
            lines.append(f"| {m} | {fmt_rate(*recall(rows, m))} | {mrr(rows, m):.2f} |")
        lines += ["", f"| Kind | fused recall@{K} [95% interval] | keyword | vector |", "|---|---|---|---|"]
        for kind in sorted(
            {r.kind for r in rows if r.answerable}, key=lambda k: min(r.qid for r in rows if r.kind == k)
        ):
            sub = [r for r in rows if r.kind == kind]
            vec = fmt_rate(*recall(sub, "vector")) if emb else "-"
            lines.append(
                f"| {kind} | {fmt_rate(*recall(sub, 'fused'))} | {fmt_rate(*recall(sub, 'keyword'))} | {vec} |"
            )
        un = [r for r in rows if not r.answerable]
        an = [r for r in rows if r.answerable]
        gate_rate = bootstrap(_per_package(un, lambda r: r.abstain))
        false_rate = bootstrap(_per_package(an, lambda r: r.abstain))
        lines += [
            "",
            f"Abstention gate (code, before any model): fires on questions 9-10 {fmt_rate(*gate_rate)}; "
            f"fires wrongly on the rest {fmt_rate(*false_rate)}.",
            "",
        ]
        if emb and split == "dev":
            sa = [r.best_similarity for r in an if r.best_similarity is not None]
            su = [r.best_similarity for r in un if r.best_similarity is not None]
            if sa and su:
                lines += [
                    f"Best similarity (dev): answerable min {min(sa):.3f}, median {sorted(sa)[len(sa) // 2]:.3f}; "
                    f"questions 9-10 max {max(su):.3f}, median {sorted(su)[len(su) // 2]:.3f}. The floor is "
                    "tuned here and frozen before any measured run.",
                    "",
                ]
    return "\n".join(lines)
