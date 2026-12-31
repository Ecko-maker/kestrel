"""Search (design 2.1): FTS5 BM25 + local vectors, fused by reciprocal rank, top 6 with at most 3 from one file.

The keyword query is the question's words, each quoted, stopwords dropped, so `Q3-2026` or `churn_rate_30d` match as
written and no FTS5 syntax gets through. Ranks only are fused, so BM25 scores and cosine distances never share a scale.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from kestrel.present.docs import ABSTAIN_FLOOR, PER_FILE_CAP, RRF_K, TOP_EACH, K
from kestrel.present.docs.embed import Embedder
from kestrel.present.docs.index import ChunkRow, DocIndex

_STOP_WORDS = (
    "a an the is it this that was were be been are of in on at to for from by with and or so just did do does what "
    "which who why how much many than then there their our we you i me my about tell show give us was wasn't isn't "
    "didn't can could would should will any some all its as into over per vs versus has have had not no"
)
STOP = frozenset(_STOP_WORDS.split())
_WORD = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.%-]*[A-Za-z0-9%]|[A-Za-z0-9]")


def words(text: str) -> list[str]:
    return [w.strip(".") for w in _WORD.findall(text)]


def key_terms(question: str) -> list[str]:
    """The question's words minus stopwords, lower-cased, in order, without repeats (design 3.4)."""
    out: list[str] = []
    for w in words(question):
        low = w.lower()
        if low not in STOP and low not in out:
            out.append(low)
    return out


def named_terms(question: str) -> list[str]:
    """Names, codes and periods in the question: words with a digit, an underscore, or a capital past the first
    letter of the sentence (EMEA, Q3, churn_rate_30d, Northwind). Each must be in a cited passage (design 3.5)."""
    out: list[str] = []
    ws = words(question)
    for i, w in enumerate(ws):
        if w.lower() in STOP or re.fullmatch(r"[\d.,]+%?", w):  # a bare number is a claim to check, not a name
            continue
        is_name = re.search(r"\d|_", w) or (w[:1].isupper() and (i > 0 or (w.isupper() and len(w) > 1)))
        if is_name and w.lower() not in out:
            out.append(w.lower())
    return out


def fts_query(question: str) -> str:
    """Each key term quoted (inner quotes doubled), joined by OR: no FTS5 operator can come from the text."""
    terms = key_terms(question)
    return " OR ".join('"' + t.replace('"', '""') + '"' for t in terms)


def contains(text: str, term: str) -> bool:
    """A term in text, as whole words (terms like q3-2026 match `Q3 2026` and `Q3-2026`)."""
    parts = [re.escape(p) for p in re.split(r"[-_.\s]+", term.lower()) if p]
    if not parts:
        return False
    return re.search(r"(?<![a-z0-9])" + r"[-_.\s]*".join(parts) + r"(?![a-z0-9])", text.lower()) is not None


@dataclass
class Hit:
    chunk: ChunkRow
    rank_kw: int | None  # 1-based, None when not in the keyword top 20
    rank_vec: int | None
    similarity: float | None
    fused: int  # 1-based rank after fusion and the per-file cap


@dataclass
class Result:
    query: str
    hits: list[Hit]
    mode: str  # fused | keyword-only
    keyword_ids: list[int] = field(default_factory=list)
    vector_ids: list[int] = field(default_factory=list)
    best_similarity: float | None = None
    abstain: bool = False  # the pre-model gate (design 3.5, way 1)
    closest: list[ChunkRow] = field(default_factory=list)


def search(
    index: DocIndex, question: str, embedder: Embedder | None, k: int = K, qvec: list[float] | None = None
) -> Result:
    """qvec: the question's embedding when the caller already has it (R0 embeds every question in one batch)."""
    kw = index.keyword(fts_query(question), TOP_EACH)
    vec: list[tuple[int, float]] = []
    if embedder is not None and index.has_vectors():
        vec = index.vector(qvec if qvec is not None else embedder.embed([question], "query")[0], TOP_EACH)
    mode = "fused" if vec or (embedder is not None and index.has_vectors()) else "keyword-only"
    score: dict[int, float] = {}
    for r, cid in enumerate(kw, 1):
        score[cid] = score.get(cid, 0.0) + 1.0 / (RRF_K + r)
    for r, (cid, _) in enumerate(vec, 1):
        score[cid] = score.get(cid, 0.0) + 1.0 / (RRF_K + r)
    order = sorted(score, key=lambda c: (-score[c], c))
    kw_rank = {c: i for i, c in enumerate(kw, 1)}
    vec_rank = {c: i for i, (c, _) in enumerate(vec, 1)}
    sim = dict(vec)
    hits: list[Hit] = []
    per_file: dict[str, int] = {}
    for cid in order:
        row = index.chunk(cid)
        if row is None:
            continue
        if per_file.get(row.document, 0) >= PER_FILE_CAP:
            continue
        per_file[row.document] = per_file.get(row.document, 0) + 1
        hits.append(Hit(row, kw_rank.get(cid), vec_rank.get(cid), sim.get(cid), len(hits) + 1))
        if len(hits) >= k:
            break
    best = max(sim.values()) if sim else None
    terms = key_terms(question)
    kw_term = any(
        any(contains(c.text + " " + c.heading, t) for t in terms) for cid in kw if (c := index.chunk(cid)) is not None
    )
    abstain = not kw_term and (best is None or best < ABSTAIN_FLOOR)
    closest = [h.chunk for h in hits[:3]]
    if not closest and vec:
        closest = [c for cid, _ in vec[:3] if (c := index.chunk(cid)) is not None]
    return Result(question, hits, mode, kw, [c for c, _ in vec], best, abstain, closest)
