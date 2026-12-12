"""Stage 2, live text mode in the console (docs/presentation-copilot-design.md section 3; `/ask` in Telegram later,
in its own PR, question 7).

A typed question gets, in order:
1. a prepared card, if the matcher finds one (code, no model): the card shows the question it was prepared for;
2. otherwise one bounded live run of the presentation agent (8 steps, 45 s), with the same guards;
3. otherwise the parking lot (a blocked, failed or timed-out run, a label below medium, or a question the data can't
   answer).

The parking lot keeps typed questions on disk in the sheet's folder (git-ignored), deleted by `kestrel present
clear` (question 8). The summary is written by code, on request only: saved next to the sheet and shown in the
console, never sent anywhere (question 9).
"""

from __future__ import annotations

import json
import re
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from kestrel.agent import ChatModel
from kestrel.present import (
    LIVE_STEPS,
    LIVE_TIMEOUT,
    MATCH_LEAD,
    MATCH_THRESHOLD,
    PresentError,
    cards,
    fingerprint,
)
from kestrel.present.model import LIVE_PROMPT, PresentTracer, make_agent, parse_json, wrap
from kestrel.present.prep import dataset_sha, load_sheet
from kestrel.present.profile import Evidence, EvidenceStore, build_registry
from kestrel.tracing import Tracer

PARKING = "parking.jsonl"
SUMMARY = "summary.md"
TRANSCRIPT = "transcript.txt"  # stage 3, only with --keep-transcript (design 8.2.2)
SPOKEN = "spoken question"  # what stands for a spoken question's text when it isn't kept
_STOP_WORDS = (
    "a an the is it this that was were be been are of in on at to for from by with and or so just did do does what "
    "which who why how much many than then there their our we you i me my about"
)
STOP = frozenset(_STOP_WORDS.split(" "))
NEGATIONS = frozenset({"not", "no", "never", "nothing", "none", "without"})  # contractions read as rhetorical
_WORD = re.compile(r"[a-z0-9][a-z0-9_.-]*[a-z0-9]|[a-z0-9]")


# --- 1. the matcher ---------------------------------------------------------------------------------------------


def normalize(text: str) -> str:
    return " ".join(_WORD.findall(text.lower()))


def content_words(text: str) -> set[str]:
    return {w for w in normalize(text).split() if w not in STOP}


def named(text: str, values: set[str]) -> set[str]:
    norm = f" {normalize(text)} "
    return {v for v in values if f" {normalize(v)} " in norm}


def negated(text: str) -> bool:
    return bool(set(normalize(text).split()) & NEGATIONS)


def score(a: str, b: str) -> float:
    if normalize(a) == normalize(b):
        return 1.0
    wa, wb = content_words(a), content_words(b)
    return len(wa & wb) / len(wa | wb) if wa | wb else 0.0


@dataclass
class Match:
    index: int | None  # the card, or None
    score: float
    second: float
    why: str = ""


def match(question: str, sheet_cards: list[cards.Card], values: set[str]) -> Match:
    """The prepared card for a question, or none (fixed rules, no model, question 6): the best word-overlap score
    over each card's question and variants must reach the threshold and lead the next card by a fixed margin;
    named values (dimension values, periods) and negation must agree."""
    q_named, q_neg = named(question, values), negated(question)
    scored: list[tuple[float, int]] = []
    for i, card in enumerate(sheet_cards):
        best = 0.0
        for text in [card.question, *card.variants]:
            if named(text, values) != q_named or negated(text) != q_neg:
                continue
            best = max(best, score(question, text))
        scored.append((best, i))
    scored.sort(reverse=True)
    top, idx = scored[0] if scored else (0.0, None)
    second = scored[1][0] if len(scored) > 1 else 0.0
    if top >= 1.0:
        return Match(idx, top, second)
    if top < MATCH_THRESHOLD:
        return Match(None, top, second, f"best score {top:.2f} under {MATCH_THRESHOLD}")
    if top - second < MATCH_LEAD:
        return Match(None, top, second, f"lead {top - second:.2f} under {MATCH_LEAD}")
    return Match(idx, top, second)


def sheet_values(store: dict[str, Evidence], sheet: dict[str, Any]) -> set[str]:
    """Named values the matcher compares: every candidate value in the pack, and the brief's periods."""
    out = {sheet["brief"]["period_a"], sheet["brief"]["period_b"]}
    for ev in store.values():
        if ev.tool == "decompose_change":
            out |= {c.value for c in cards.candidates(ev.result) if c.value not in ("price", "volume", "mix")}
    return {v for v in out if v}


# --- 2. the live run --------------------------------------------------------------------------------------------


def live_prompt(sheet: dict[str, Any], pack: dict[str, Evidence], question: str) -> str:
    """The live run's user message (also printed by scripts/present_attack_worksheet.py --show)."""
    b = sheet["brief"]
    listed = "\n".join(f"{e.id}: {e.tool}({json.dumps(e.args, sort_keys=True)})" for e in pack.values())
    return (
        f"Dataset `{sheet['dataset']['name']}`, metric {b['metric']}, period_a {b['period_a']}, period_b "
        f"{b['period_b']}. Prepared evidence you may cite by id:\n{listed}\n\nThe question:\n"
        f"{wrap('question', question)}"
    )


@dataclass
class Shown:
    time: str
    question: str
    status: str
    label: str | None
    source: str  # prepared | live | parked
    reason: str = ""
    spoken: bool = False


@dataclass
class LiveSession:
    folder: Path
    sheet: dict[str, Any]
    pack: dict[str, Evidence]
    llm: ChatModel
    data_folder: Path
    tracer: Tracer = field(default_factory=PresentTracer)
    timeout: float = LIVE_TIMEOUT
    now: Callable[[], datetime] = lambda: datetime.now(UTC)
    shown: list[Shown] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.cards = [cards.Card.from_json(c) for c in self.sheet["cards"]]
        self.values = sheet_values(self.pack, self.sheet)
        self.store = EvidenceStore(self.data_folder, "L")  # one per session: L-E ids never repeat
        self.registry = build_registry(self.store, Path(self.sheet["brief"]["folder"]))

    def prepared(self, question: str) -> cards.Card | None:
        """The prepared card the matcher picks (code, no model), showing the question it was prepared for; or None."""
        m = match(question, self.cards, self.values)
        if m.index is None:
            return None
        card = cards.Card.from_json(self.cards[m.index].to_json())
        card.prepared_for, card.question = card.question, question
        return card

    def ask(self, question: str) -> cards.Card:
        question = question.strip()[:500]
        card = self.prepared(question)
        if card is not None:
            self._record(card, "prepared")
            return card
        card = self.live(question)
        self._record(card, "live" if card.status != cards.PARKED else "parked")
        return card

    def live(self, question: str, reason: str = "question", tracer: Tracer | None = None) -> cards.Card:
        """One bounded live run. reason is the session's taint source: question (typed) or speech (stage 3, after
        your tap); tracer replaces the session's for that run (spoken text: length and hash only, design 8.2.2)."""
        prompt = live_prompt(self.sheet, self.pack, question)
        agent = make_agent(self.llm, self.registry, LIVE_PROMPT, reason, LIVE_STEPS, tracer or self.tracer)
        box: dict[str, Any] = {}

        def run() -> None:
            try:
                box["result"] = agent.run(prompt)
            except Exception as e:  # never crash the console
                box["error"] = type(e).__name__

        t = threading.Thread(target=run, daemon=True)
        t.start()
        t.join(self.timeout)
        if t.is_alive():
            return cards.parked(question, f"no answer within {self.timeout:g} s")
        result = box.get("result")
        if result is None or result.stop_reason != "answered":
            reason = box.get("error") or (result.stop_reason if result else "no result")
            return cards.parked(question, f"the live run didn't answer ({reason})")
        data = parse_json(result.text)
        if isinstance(data, dict) and isinstance(data.get("answers"), list) and data["answers"]:
            data = data["answers"][0]
        draft = cards.Draft.from_json(data, result.text)
        store = {**self.pack, **self.store.items}
        card = cards.build(question, draft, store)
        if card.status == cards.NEEDS_CHECKING and card.label is None and not card.lines:
            return cards.parked(question, card.reason or "no grounded answer")
        return card

    # --- 3. the parking lot and the summary --------------------------------------------------------------------

    def _record(self, card: cards.Card, source: str, spoken: bool = False, keep_text: bool = True) -> None:
        """A spoken question is someone else's words: without --keep-transcript only its time, reason and the card
        shown are kept, never its text (design 8.2.6, question 5)."""
        when = self.now().isoformat(timespec="seconds")
        text = card.question if keep_text or not spoken else None
        self.shown.append(Shown(when, text or SPOKEN, card.status, card.label, source, card.reason, spoken))
        if card.status == cards.PARKED or (card.status == cards.NEEDS_CHECKING and source == "live"):
            entry: dict[str, Any] = {"time": when, "question": text, "reason": card.reason or card.status}
            if spoken:
                entry["spoken"] = True
            with (self.folder / PARKING).open("a", encoding="utf-8") as f:
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")

    def summary(self) -> str:
        """Code only (no model): questions asked, cards with their labels, parked questions with reasons."""
        parked = read_parking(self.folder)
        lines = [
            f"# Session summary: {self.sheet['name']}",
            "",
            f"Written {self.now().isoformat(timespec='seconds')} by code; nothing was sent anywhere.",
            "",
            f"## Questions asked this session ({len(self.shown)})",
            "",
        ]
        for s in self.shown:
            label = f" ({s.label})" if s.label else ""
            if s.spoken and s.question == SPOKEN:
                lines.append(f"- {s.time} spoken question, {s.status}{label} ({s.reason or s.source})")
            else:
                lines.append(f"- {s.time} [{s.source}] {s.status}{label}: {s.question}")
        lines += ["", f"## Parking lot ({len(parked)})", ""]
        for p in parked:
            if p.get("spoken") and not p.get("question"):
                lines.append(f"- {p['time']} spoken question, parked ({p['reason']})")
            else:
                lines.append(f"- {p['time']}: {p['question']} (why: {p['reason']})")
        text = "\n".join(lines) + "\n"
        (self.folder / SUMMARY).write_text(text, encoding="utf-8")
        return text


def read_parking(folder: Path) -> list[dict[str, Any]]:
    path = Path(folder) / PARKING
    if not path.is_file():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


def clear(folder: Path) -> list[str]:
    """Delete the parking lot, the summary and a kept transcript (question 8; stage 3 question 5). The sheet stays."""
    removed = []
    for name in (PARKING, SUMMARY, TRANSCRIPT):
        p = Path(folder) / name
        if p.is_file():
            p.unlink()
            removed.append(name)
    return removed


def open_session(
    folder: Path, llm: ChatModel, provider: str, model: str, data_folder: Path, tracer: Tracer | None = None
) -> LiveSession:
    """Load a sheet; refuse it when the mode or the dataset changed since prep (design 2.4 and 6)."""
    sheet, pack = load_sheet(folder)
    now_fp = fingerprint(provider, model)["sha"]
    if sheet["fingerprint"]["sha"] != now_fp:
        raise PresentError(
            f"the sheet was made by mode {sheet['fingerprint']['sha']}, this is {now_fp} (a different version, "
            "provider or model): run `kestrel present prep` again"
        )
    try:
        sha = dataset_sha(data_folder, sheet["dataset"]["name"])
    except Exception:
        sha = ""
    if sha != sheet["dataset"]["sha256"]:
        raise PresentError("the dataset changed since the sheet was made: run `kestrel present prep` again")
    return LiveSession(Path(folder), sheet, pack, llm, data_folder, tracer or PresentTracer())


def console(session: LiveSession, read: Callable[[], str] = input, write: Callable[[str], None] = print) -> None:
    write(
        f"Presentation mode: {session.sheet['name']} ({len(session.cards)} prepared cards). Type a question; "
        "/summary writes the session summary; /quit ends. Cards stay on this screen."
    )
    while True:
        try:
            line = read().strip()
        except EOFError, KeyboardInterrupt:
            write("")
            return
        if not line:
            continue
        if line.lower() in ("/quit", "/exit"):
            return
        if line.lower() == "/summary":
            write(session.summary())
            write(f"(saved to {session.folder / SUMMARY})")
            continue
        write(session.ask(line).render())
