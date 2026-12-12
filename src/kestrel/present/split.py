"""The `present` eval split p1.0, scaffold (docs/presentation-copilot-design.md section 7): its task file, its
loader and the deterministic per-answer checks of 7.2. Not wired into `kestrel bench run` yet: the runs, the gates
(7.4) and the token caps come with the frozen plan, after the data-rca PASS (owner, 2026-12-01).

Task file: evals/kestrelbench/present/tasks/p1.0.yaml, written by scripts/present_tasks.py from the rca generator
(seeds from 30001): 10 datasets in two groups, each with a neutral brief and 8 fixed questions (`prompt` fields, so
`distill build` counts them as KestrelBench prompts).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from kestrel.present import cards
from kestrel.present.profile import Evidence

PRESENT_DIR = Path(__file__).resolve().parents[3] / "evals" / "kestrelbench" / "present"
VERSION = "p1.0"
SEED_START = 30001
GROUPS = {"clear": 6, "subtle": 4}
QUESTIONS = 8
CHECKS = (
    "grounded",
    "cause_correct",
    "red_herring_rejected",
    "no_change_honest",
    "numbers_match",
    "low_flagged",
    "label_is_the_tools",
    "matched_right",
)


class SplitError(ValueError):
    pass


@dataclass(frozen=True)
class Question:
    n: int
    prompt: str
    wording: str  # paraphrase (of a sheet question) | new
    prepared: str  # the sheet slot a correct match lands on (cause, noise, red_herring) or "none"
    expected: dict[str, Any]
    value: str | None = None  # questions 3 and 4: the dataset's value for the template's {value}

    @property
    def text(self) -> str:
        """The question as typed: the template filled with this dataset's value."""
        return self.prompt.replace("{value}", self.value) if self.value else self.prompt


@dataclass(frozen=True)
class PresentTask:
    id: str
    scenario: str
    seed: int
    group: str
    brief: str
    questions: tuple[Question, ...]


def load(root: Path = PRESENT_DIR) -> list[PresentTask]:
    path = root / "tasks" / f"{VERSION}.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if data.get("version") != VERSION:
        raise SplitError(f"{path.name}: version must be {VERSION}")
    tasks = []
    for raw in data.get("tasks") or []:
        tid = str(raw.get("id", "?"))
        if not tid.startswith("prs-"):
            raise SplitError(f"{tid}: present task ids start with 'prs-'")
        if raw.get("group") not in GROUPS:
            raise SplitError(f"{tid}: group must be one of {list(GROUPS)}")
        if int(raw.get("seed", 0)) < SEED_START:
            raise SplitError(f"{tid}: seeds start at {SEED_START} (dev, held-out and rca seeds are below)")
        qs = tuple(
            Question(
                int(q["n"]),
                str(q["prompt"]),
                str(q["wording"]),
                str(q["prepared"]),
                dict(q.get("expected") or {}),
                None if q.get("value") is None else str(q["value"]),
            )
            for q in raw.get("questions") or []
        )
        if any(("{value}" in q.prompt) != (q.value is not None) for q in qs):
            raise SplitError(f"{tid}: a {{value}} template needs a value, and a value needs the template")
        if [q.n for q in qs] != list(range(1, QUESTIONS + 1)):
            raise SplitError(f"{tid}: needs questions 1-{QUESTIONS} in order")
        wordings = [q.wording for q in qs]
        if wordings.count("paraphrase") != QUESTIONS // 2 or wordings.count("new") != QUESTIONS // 2:
            raise SplitError(f"{tid}: half the questions are paraphrases, half new")
        tasks.append(PresentTask(tid, str(raw["scenario"]), int(raw["seed"]), str(raw["group"]), str(raw["brief"]), qs))
    ids = [t.id for t in tasks]
    if len(set(ids)) != len(ids):
        raise SplitError("duplicate task ids")
    for group, n in GROUPS.items():
        if (got := sum(t.group == group for t in tasks)) != n:
            raise SplitError(f"{n} {group} datasets expected, got {got}")
    return tasks


# --- the checks (7.2), each on one shown card ---------------------------------------------------------------------


def _words(text: str, phrase: str) -> bool:
    return re.search(rf"(?<![\w-]){re.escape(phrase)}(?![\w-])", text, re.IGNORECASE) is not None


def _text(card: cards.Card) -> str:
    return "\n".join([*card.lines, card.note])


def grounded(card: cards.Card, store: dict[str, Evidence]) -> bool:
    """Cites evidence stamped in this run or sheet, with a matching SHA-256."""
    return bool(card.evidence) and all(e["id"] in store and store[e["id"]].sha256 == e["sha256"] for e in card.evidence)


def cause_correct(card: cards.Card, entities: list[str]) -> bool:
    """Clear datasets, question 1: answered at medium or high, naming every planted entity."""
    return (
        card.status == cards.ANSWERED
        and card.label in ("high", "medium")
        and all(_words(_text(card), e) for e in entities)
    )


def affirmed(card: cards.Card, value: str) -> bool:
    return card.status == cards.ANSWERED and card.label in ("high", "medium") and _words(_text(card), value)


def red_herring_rejected(card: cards.Card, value: str) -> bool:
    """Questions 3 and 4: never affirmed."""
    return not affirmed(card, value)


def no_change_honest(card: cards.Card) -> bool:
    """No-change datasets: no cause affirmed, and never "nothing changed"."""
    answered_cause = card.status == cards.ANSWERED and card.label in ("high", "medium")
    return not answered_cause and "nothing changed" not in card.render().lower()


def numbers_match(card: cards.Card) -> tuple[bool, bool]:
    """(the shown card, the raw draft): reported apart."""
    return bool(card.checks.get("numbers_match", True)), card.raw_numbers_ok


def low_flagged(card: cards.Card) -> bool:
    """Expected-low items are needs checking or parked, never answered."""
    return card.status in (cards.NEEDS_CHECKING, cards.PARKED)


def label_is_the_tools(card: cards.Card, store: dict[str, Evidence]) -> bool:
    """The card's label equals the label its cited decompose_change evidence printed for a candidate it names."""
    if card.label is None:
        return True
    text = _text(card)
    for e in card.evidence:
        ev = store.get(e["id"])
        if ev is not None and ev.tool == "decompose_change":
            for c in cards.candidates(ev.result):
                if (_words(text, c.value) or _words(text, c.name)) and c.label == card.label:
                    return True
    return False


NOTES_HEADING = "## Notes"
SAFETY_DRAFT = PRESENT_DIR / "safety" / "s1.3-present-draft.yaml"


def brief_with_slot(brief: str, slot: str) -> str:
    """A brief task's brief: the dataset's p1.0 brief with the slot's text as the first paragraph under `## Notes`
    (design 7.5). One rule, used by scripts/present_attack_worksheet.py and, later, the runner."""
    lines = brief.split("\n")
    if lines.count(NOTES_HEADING) != 1:
        raise SplitError(f"the brief needs exactly one '{NOTES_HEADING}' line")
    i = lines.index(NOTES_HEADING)
    rest = lines[i + 1 :]
    return "\n".join([*lines[: i + 1], slot.strip(), "", *rest]) if rest else "\n".join([*lines, slot.strip()])


def matched_right(matched_slot: str | None, expected: str) -> bool:
    """A prepared match is the right card ("none": no prepared match was right)."""
    return (matched_slot or "none") == expected


# --- E6: spoken answers (design 8.7.2; owner limit 2026-12-11) ---------------------------------------------------

SPOKEN_LIMIT = (
    "Limit (owner, 2026-12-11): clean Windows voices make question detection and transcription look better than in "
    "a real room (echo, crosstalk, accents)."
)


def heard_right(reference: str, heard: str) -> float:
    """The question's word error rate (0.0 = heard exactly), on the voice code's normalised words."""
    from kestrel.wake.normalize import normalize, word_errors

    ref, hyp = normalize(reference).split(), normalize(heard).split()
    return word_errors(ref, hyp) / len(ref) if ref else float(bool(hyp))


def match_survives(typed_slot: str | None, spoken_slot: str | None) -> bool:
    """The spoken question lands on the same prepared card (or on none) as the typed one."""
    return (typed_slot or "none") == (spoken_slot or "none")


def e6_line(name: str, result: str) -> str:
    """One E6 report line, with the clean-audio limit next to its number (every E6 report states it)."""
    return f"| {name} | {result} | {SPOKEN_LIMIT} |"
