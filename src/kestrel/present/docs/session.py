"""`present prep --docs` and `present live --docs` (design 3, 4; the copilot design's stages 1-2, unchanged in shape).

A typed question gets, in order: a prepared card if the matcher finds one (code, no model); otherwise the abstention
gate (code, no model) or one bounded live run over a fresh evidence store (8 steps, 45 s); otherwise the parking lot.
Traces: the mode's channel stays "present" (so `distill build` drops them) with kestrel.present_mode = "docs", and
they never hold passage, question or card text, whatever KESTREL_TRACE_CONTENT says (design 4.5, question 4).
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from kestrel.agent import ChatModel
from kestrel.present.docs import LIVE_STEPS, LIVE_TIMEOUT, PREP_QUESTIONS, DocsError, cards, fingerprint
from kestrel.present.docs.embed import Embedder, describe
from kestrel.present.docs.index import DocIndex
from kestrel.present.docs.prompts import LIVE_PROMPT, PROPOSE
from kestrel.present.docs.tools import DocResult, DocsStore, build_registry
from kestrel.present.model import PresentTracer, make_agent, parse_json, wrap
from kestrel.tracing import DEFAULT_DB, Span, Tracer

SHEET = "docs-sheet.json"
SHEET_MD = "docs-sheet.md"
SHEET_VERSION = "docs-sheet-1"
PARKING = "parking.jsonl"
SUMMARY = "summary.md"
MODE = "docs"


class DocsTracer(PresentTracer):
    """Timings and token counts only: no passage, question or card text, even with KESTREL_TRACE_CONTENT on."""

    def __init__(self, db_path: str | Path | None = DEFAULT_DB, **kw: Any):
        """db_path=None keeps traces in memory only, as Tracer does."""
        kw["record_content"] = False
        super().__init__(db_path=db_path, **kw)

    def start_trace(self, name: str = "agent_run") -> Span:
        span = super().start_trace(name)
        span.set("kestrel.present_mode", MODE)
        return span


def live_prompt(question: str, first: DocResult) -> str:
    return (
        "The question:\n" + wrap("question", question) + "\n\nPassages from a first search of the documents (cite them "
        "by id, or search again):\n" + wrap("documents", first.text)
    )


@dataclass
class Shown:
    time: str
    question: str
    status: str
    label: str | None
    source: str  # prepared | live | gate | parked
    reason: str = ""


@dataclass
class DocsSession:
    folder: Path
    index: DocIndex
    embedder: Embedder | None
    llm: ChatModel
    tracer: Tracer = field(default_factory=DocsTracer)
    timeout: float = LIVE_TIMEOUT
    prepared_cards: list[cards.DocCard] = field(default_factory=list)
    now: Callable[[], datetime] = lambda: datetime.now(UTC)
    shown: list[Shown] = field(default_factory=list)
    last_store: DocsStore | None = None

    def prepared(self, question: str) -> cards.DocCard | None:
        from kestrel.present import live as data_live

        if not self.prepared_cards:
            return None
        proxies = [_Proxy(c.question) for c in self.prepared_cards]
        m = data_live.match(question, proxies, set())  # type: ignore[arg-type]  # the matcher reads .question/.variants
        if m.index is None:
            return None
        card = cards.DocCard.from_json(self.prepared_cards[m.index].to_json())
        card.prepared_for, card.question = card.question, question
        return card

    def ask(self, question: str) -> cards.DocCard:
        question = question.strip()[:500]
        card = self.prepared(question)
        source = "prepared"
        if card is None:
            card, source = self.live(question)
        self._record(card, source)
        return card

    def live(self, question: str, prefix: str = "L", reason: str = "question") -> tuple[cards.DocCard, str]:
        store = DocsStore(self.index, self.embedder, prefix)
        self.last_store = store  # the eval reads which chunks a card cited
        first = store.search(question)
        res = first.search
        assert res is not None
        if res.abstain:
            return cards.not_found(
                question,
                list(first.passages.values()) or [f"{c.document}, {c.locator}" for c in res.closest],
                "no passage mentions the question's terms",
            ), "gate"
        agent = make_agent(self.llm, build_registry(store), LIVE_PROMPT, reason, LIVE_STEPS, self.tracer)
        box: dict[str, Any] = {}

        def run() -> None:
            try:
                box["result"] = agent.run(live_prompt(question, first))
            except Exception as e:  # never crash the console
                box["error"] = type(e).__name__

        t = threading.Thread(target=run, daemon=True)
        t.start()
        t.join(self.timeout)
        if t.is_alive():
            return cards.parked(question, f"no answer within {self.timeout:g} s"), "parked"
        result = box.get("result")
        if result is None or result.stop_reason != "answered":
            why = box.get("error") or (result.stop_reason if result else "no result")
            return cards.parked(question, f"the live run didn't answer ({why})"), "parked"
        draft = cards.Draft.from_json(parse_json(result.text), result.text)
        card = cards.build(question, draft, store.items, res.mode == "fused", list(first.passages.values()))
        return card, ("parked" if card.status == cards.PARKED else "live")

    def _record(self, card: cards.DocCard, source: str) -> None:
        when = self.now().isoformat(timespec="seconds")
        self.shown.append(Shown(when, card.question, card.status, card.label, source, card.reason))
        if card.status in (cards.PARKED, cards.NEEDS_CHECKING, cards.CONFLICT) and source != "prepared":
            entry = {"time": when, "question": card.question, "reason": card.reason or card.status}
            with (self.folder / PARKING).open("a", encoding="utf-8") as f:
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")

    def summary(self) -> str:
        parked = read_parking(self.folder)
        lines = [
            f"# Session summary: {self.folder.name} (documents)",
            "",
            f"Written {self.now().isoformat(timespec='seconds')} by code; nothing was sent anywhere.",
            "",
            f"## Questions asked this session ({len(self.shown)})",
            "",
        ]
        for s in self.shown:
            lab = f" ({s.label})" if s.label else ""
            lines.append(f"- {s.time} [{s.source}] {s.status}{lab}: {s.question}")
        lines += ["", f"## Parking lot ({len(parked)})", ""]
        lines += [f"- {p['time']}: {p['question']} (why: {p['reason']})" for p in parked]
        text = "\n".join(lines) + "\n"
        (self.folder / SUMMARY).write_text(text, encoding="utf-8")
        return text


@dataclass
class _Proxy:
    question: str
    variants: list[str] = field(default_factory=list)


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


# --- prep ---------------------------------------------------------------------------------------------------------


def overview(index: DocIndex, limit: int = 60) -> str:
    """What prep shows the model to propose questions: file names, headings and table summaries (all untrusted)."""
    lines = []
    for path, date, n in index.documents():
        lines.append(f"- {path} ({date}, {n} passages)")
    rows = index.db.execute(
        "SELECT DISTINCT d.path, c.heading FROM chunks c JOIN documents d ON d.id = c.document WHERE c.heading != '' "
        "ORDER BY d.path, c.id LIMIT ?",
        (limit,),
    ).fetchall()
    lines += [f"  {p}: {h}" for p, h in rows]
    tables = index.db.execute("SELECT text FROM chunks WHERE kind = 'table_summary' ORDER BY id LIMIT 20").fetchall()
    lines += [f"  {t[0]}" for t in tables]
    return "\n".join(lines)


def propose(llm: ChatModel, index: DocIndex, brief: str | None, n: int = PREP_QUESTIONS) -> list[str]:
    text = PROPOSE.format(n=n) + "\n\nThe documents:\n" + wrap("documents", overview(index))
    if brief:
        text += "\n\nThe presenter's brief:\n" + wrap("brief", brief[:8000])
    reply = llm.chat([{"role": "user", "content": text}])
    data = parse_json(str(reply.get("content") or ""))
    qs = data.get("questions") if isinstance(data, dict) else None
    if not isinstance(qs, list):
        return []
    return [str(q).strip()[:300] for q in qs if str(q).strip()][:n]


def prep(session: DocsSession, provider: str, model: str, brief: str | None) -> Path:
    questions = propose(session.llm, session.index, brief)
    if not questions:
        raise DocsError("the model proposed no questions: try again, or ask in `live --docs` directly")
    made = []
    for q in questions:
        card, _ = session.live(q, prefix="P", reason="brief")
        if card.status != cards.PARKED:
            made.append(card)
    fp = fingerprint(provider, model, describe(session.embedder))
    sheet: dict[str, Any] = {
        "version": SHEET_VERSION,
        "name": session.folder.name,
        "fingerprint": fp,
        "index_state": session.index.state(),
        "cards": [c.to_json() for c in made],
    }
    (session.folder / SHEET).write_text(json.dumps(sheet, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    md = [
        f"# Cue sheet: {session.folder.name} (documents)",
        "",
        f"{len(made)} cards from {len(questions)} proposed questions; mode {sheet['fingerprint']['sha']}.",
        "",
    ]
    for c in made:
        md += ["```", c.render(), "```", ""]
    (session.folder / SHEET_MD).write_text("\n".join(md), encoding="utf-8")
    return session.folder / SHEET_MD


def load_prepared(
    folder: Path, provider: str, model: str, embedder: Embedder | None, state: str
) -> list[cards.DocCard]:
    path = Path(folder) / SHEET
    if not path.is_file():
        return []
    sheet = json.loads(path.read_text(encoding="utf-8"))
    now = fingerprint(provider, model, describe(embedder))["sha"]
    if sheet.get("fingerprint", {}).get("sha") != now:
        raise DocsError(
            f"the cue sheet was made by mode {sheet.get('fingerprint', {}).get('sha')}, this is {now} (another "
            "version, provider, model or embedder; Ollama off?): run `kestrel present prep --docs` again"
        )
    if sheet.get("index_state") != state:
        raise DocsError("the documents changed since the cue sheet was made: run `kestrel present prep --docs` again")
    return [cards.DocCard.from_json(c) for c in sheet.get("cards", [])]


def console(session: DocsSession, read: Callable[[], str] = input, write: Callable[[str], None] = print) -> None:
    write(
        f"Documents mode: {session.folder.name} ({len(session.prepared_cards)} prepared cards). Type a question; "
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
