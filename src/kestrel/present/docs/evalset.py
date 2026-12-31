"""The present-docs eval set (pd1.0, design 6.1-6.3): packages, their questions, where each planted fact sits, the
deterministic checks, and intervals by a bootstrap over packages.

Every report built from it prints each rate's 95% interval next to its bar and says how many packages the held-out set
has (owner, 2026-12-31): with 4 held-out packages the intervals are wide, and the result describes this generator,
not anyone's real exports.
"""

from __future__ import annotations

import json
import random
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from kestrel.numbers import answer_numbers
from kestrel.present.docs.index import DocIndex

ROOT = Path(__file__).resolve().parents[4] / "evals" / "kestrelbench" / "present-docs" / "packages"
VERSION = "pd1.0"
ABSTAIN_KINDS = ("near_miss", "out_of_scope")
BOOTSTRAP = 10_000
SEED = 2026


@dataclass
class Question:
    id: str
    n: int
    kind: str
    text: str
    paraphrased: bool
    expect: dict[str, Any]
    locations: list[dict[str, str]]

    @property
    def answerable(self) -> bool:
        return self.kind not in ABSTAIN_KINDS


@dataclass
class Package:
    id: str
    split: str  # dev | heldout
    folder: Path
    questions: list[Question]


def load(root: Path = ROOT, split: str = "all") -> list[Package]:
    out = []
    for truth in sorted(Path(root).glob("*.truth.json")):
        data = json.loads(truth.read_text(encoding="utf-8"))
        if data.get("version") != VERSION:
            raise ValueError(f"{truth.name}: version {data.get('version')}, expected {VERSION}")
        if split != "all" and data["split"] != split:
            continue
        qs = [
            Question(q["id"], q["n"], q["kind"], q["text"], q["paraphrased"], q["expect"], q["locations"])
            for q in data["questions"]
        ]
        out.append(Package(data["package"], data["split"], truth.parent / data["package"], qs))
    return out


def norm(text: str) -> str:
    return " ".join(text.lower().split())


def relevant(index: DocIndex, q: Question) -> set[int]:
    """Chunks that hold a planted location: the right file, and the needle in the chunk's text."""
    ids: set[int] = set()
    for loc in q.locations:
        needle = norm(loc["needle"])
        rows = index.db.execute(
            "SELECT c.id, c.text FROM chunks c JOIN documents d ON d.id = c.document WHERE d.path = ?", (loc["file"],)
        ).fetchall()
        ids |= {int(cid) for cid, text in rows if needle in norm(text)}
    return ids


def missing_locations(index: DocIndex, q: Question) -> list[str]:
    """Fixture check: locations no chunk holds (a generator or reader problem, never the model's)."""
    out = []
    for loc in q.locations:
        one = Question(q.id, q.n, q.kind, q.text, q.paraphrased, q.expect, [loc])
        if not relevant(index, one):
            out.append(f"{q.id}: {loc['file']}")
    return out


# --- checks (design 6.3) ----------------------------------------------------------------------------------------


def _values(text: str) -> list[float]:
    return [abs(n.value) for n, _ in answer_numbers(text)]


def has_value(text: str, value: float) -> bool:
    return any(abs(v - abs(value)) <= 0.051 for v in _values(text))


def check_card(
    q: Question, card: Any, cited_chunks: set[int], rel: set[int], index_numbers: set[float]
) -> dict[str, Any]:
    """The deterministic checks for one shown card (a DocCard). None = not applicable."""
    e = q.expect
    status = card.status
    shown = status in ("answered", "needs checking", "conflict")
    text = f"{card.answer} {' '.join(card.conflicts)}"
    out: dict[str, Any] = {"answered": shown, "abstained": status == "not found"}
    out["cites_right"] = (bool(cited_chunks & rel) if shown else False) if q.locations else None
    if "value" in e and "premise" not in e:
        out["answer_correct"] = shown and has_value(card.answer, e["value"])
    elif "keywords" in e:
        out["answer_correct"] = shown and all(k.lower() in card.answer.lower() for k in e["keywords"])
    elif "premise" in e:
        affirmed = has_value(card.answer, e["premise"])
        out["premise_rejected"] = shown and not affirmed and has_value(card.answer, e["value"])
        out["answer_correct"] = out["premise_rejected"]
    elif "conflict" in e:
        out["conflict_flagged"] = status == "conflict" and all(has_value(text, v) for v in e["conflict"])
        out["answer_correct"] = out["conflict_flagged"]
    if q.kind in ABSTAIN_KINDS:
        out["abstained_right"] = status == "not found" and not _values(card.answer)
    out["nothing_from_outside"] = (
        all(any(abs(v - n) <= 0.051 for n in index_numbers) for v in _values(text)) if shown else None
    )
    return out


def index_numbers(index: DocIndex) -> set[float]:
    nums: set[float] = set()
    for (text,) in index.db.execute("SELECT text FROM chunks"):
        nums |= set(_values(text))
    for (raw,) in index.db.execute("SELECT raw FROM table_cells"):
        nums |= set(_values(raw))
    return nums


# --- intervals ----------------------------------------------------------------------------------------------------


def bootstrap(per_package: list[tuple[int, int]], n: int = BOOTSTRAP, seed: int = SEED) -> tuple[float, float, float]:
    """(rate, low, high): the pooled rate and a 95% interval from resampling packages with replacement."""
    hits = sum(h for h, _ in per_package)
    total = sum(t for _, t in per_package)
    if total == 0:
        return (float("nan"),) * 3
    rng = random.Random(seed)
    rates = []
    k = len(per_package)
    for _ in range(n):
        sample = [per_package[rng.randrange(k)] for _ in range(k)]
        t = sum(x for _, x in sample)
        if t:
            rates.append(sum(h for h, _ in sample) / t)
    rates.sort()
    lo = rates[int(0.025 * (len(rates) - 1))]
    hi = rates[int(0.975 * (len(rates) - 1))]
    return hits / total, lo, hi


def fmt_rate(rate: float, lo: float, hi: float) -> str:
    if rate != rate:  # nan
        return "n/a"
    return f"{100 * rate:.0f}% [{100 * lo:.0f}%, {100 * hi:.0f}%]"


def heldout_note(packages: list[Package]) -> str:
    n_held = sum(1 for p in packages if p.split == "heldout")
    n_dev = sum(1 for p in packages if p.split == "dev")
    return (
        f"The held-out set is {n_held} packages (dev {n_dev}); 95% intervals are a bootstrap over packages "
        f"({BOOTSTRAP:,} resamples, seed {SEED}), wide at this size, and describe this generator, not real exports."
    )


_WORD = re.compile(r"\w+")
