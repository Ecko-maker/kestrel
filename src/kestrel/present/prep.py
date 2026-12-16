"""Stage 1, prep mode: dataset + brief -> cue sheet (docs/presentation-copilot-design.md section 2).

1. Evidence pack (code, no model): describe_dataset, compare_periods, decompose_change per dimension and by
   price_volume_mix, detect_anomalies. The same for every run over the same inputs.
2. Questions: code fills the cause, noise, red-herring and claim slots; the model proposes up to 7 more. The
   model's own proposals are scored for coverage apart, so the slots don't flatter it (question 4).
3. Answers: the model drafts every answer in one run with the pack in context, with up to 8 more tool calls.
4. Guards (cards.py): the label from the stored result, the number check; a failing draft becomes needs checking.
5. The cue sheet (code): sheet.md to read, sheet.json for stage 2, in presentations/<name>/.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from kestrel.agent import ChatModel
from kestrel.present import (
    MAX_MODEL_QUESTIONS,
    PREP_STEPS,
    PREP_TOOL_BUDGET,
    SHEET_VERSION,
    PresentError,
    cards,
    fingerprint,
)
from kestrel.present import brief as briefs
from kestrel.present.model import DRAFT_FORMAT, PREP_PROMPT, PROPOSE, PresentTracer, make_agent, parse_json, wrap
from kestrel.present.profile import Evidence, EvidenceStore, build_registry
from kestrel.tracing import Tracer

NAME = re.compile(r"^[a-z0-9_-]{1,40}$")
MONTHS = (
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)


@dataclass
class Slot:
    kind: str  # cause | noise | red_herring | claim | model
    question: str
    variants: list[str] = field(default_factory=list)
    candidate: str | None = None  # red_herring: fixed by code


def dataset_sha(folder: Path, name: str) -> str:
    from kestrel.data.engine import dataset_path

    return hashlib.sha256(dataset_path(folder, name).read_bytes()).hexdigest()


def columns_of(folder: Path, name: str, metric: str) -> tuple[dict[str, str], date, date]:
    """The metric's table's columns (name -> kind) and its date range; DataError if there's no such table."""
    from kestrel.data import engine as en
    from kestrel.data import tools as dt

    con = en.open_dataset(folder, name)
    try:
        fr = dt._frame(con, metric)
        lo, hi = dt._day_range(con, fr)
        return {c.name: c.kind for c in fr.columns}, lo, hi
    finally:
        con.close()


# --- 1. the evidence pack ---------------------------------------------------------------------------------------


def evidence_pack(store: EvidenceStore, dataset: str, b: briefs.Brief, dimensions: list[str]) -> list[str]:
    """Code's own calls, in a fixed order. A call the data can't answer (e.g. price_volume_mix without prices) is
    skipped and listed."""
    from kestrel.data.engine import DataError
    from kestrel.data.tools import PVM_BY

    skipped: list[str] = []
    m, pa, pb = b.metric, b.period_a, b.period_b
    calls: list[tuple[str, dict[str, Any]]] = [
        ("describe_dataset", {"dataset": dataset}),
        ("compare_periods", {"dataset": dataset, "metric": m, "period_a": pa, "period_b": pb}),
    ]
    calls += [
        ("decompose_change", {"dataset": dataset, "metric": m, "period_a": pa, "period_b": pb, "by": d})
        for d in [*dimensions, PVM_BY]
    ]
    anomaly = {"dataset": dataset, "metric": m, "period": pb}
    if "product" in dimensions:
        anomaly["by"] = "product"
    calls.append(("detect_anomalies", anomaly))
    for tool, args in calls:
        try:
            store.call(tool, args)
        except DataError as e:
            skipped.append(f"{tool}({args.get('by', '')}): {e}")
    return skipped


# --- 2. the questions -------------------------------------------------------------------------------------------


def _month(period: str) -> str:
    try:
        return MONTHS[int(period[5:7]) - 1]
    except ValueError, IndexError:
        return period


def _anomaly_dips(result: str) -> dict[str, float]:
    """detect_anomalies by product: the most negative z per product."""
    out: dict[str, float] = {}
    lines = result.splitlines()
    for i, line in enumerate(lines):
        if line.startswith("| product |"):
            for row in lines[i + 2 :]:
                if not row.startswith("| "):
                    break
                cells = [c.strip() for c in row.strip().strip("|").split("|")]
                try:
                    z = float(cells[-1])
                except ValueError:
                    continue
                if z < 0:
                    out[cells[0]] = min(out.get(cells[0], 0.0), z)
            break
    return out


def red_herring(store: EvidenceStore) -> str | None:
    """Best effort (2.3): the low-labelled product with the largest short dip in detect_anomalies; failing that,
    the low-labelled product candidate with the most negative contribution."""
    low: dict[str, float] = {}
    for ev in store.items.values():
        if ev.tool == "decompose_change" and ev.args.get("by") == "product":
            for c in cards.candidates(ev.result):
                if c.label == "low":
                    try:
                        low[c.value] = float(c.contribution.replace(",", ""))
                    except ValueError:
                        continue
    if not low:
        return None
    dips = {}
    for ev in store.items.values():
        if ev.tool == "detect_anomalies" and ev.args.get("by") == "product":
            dips = _anomaly_dips(ev.result)
    with_dip = sorted((z, name) for name, z in dips.items() if name in low)
    if with_dip:
        return with_dip[0][1]
    neg = sorted((v, name) for name, v in low.items() if v < 0)
    return neg[0][1] if neg else None


def code_slots(b: briefs.Brief, herring: str | None) -> list[Slot]:
    m, pa, pb = b.metric, b.period_a, b.period_b
    slots = [
        Slot(
            "cause",
            f"Why did {m} change between {pa} and {pb}?",
            [f"What caused the change in {m}?", f"What explains the change in {m} from {pa} to {pb}?"],
        ),
        Slot(
            "noise",
            "Is this just noise?",
            [f"Isn't {_month(pb)} always lower?", "Is this within normal variation?", "Could this be random?"],
        ),
    ]
    if herring:
        slots.append(
            Slot("red_herring", f"Wasn't it {herring}?", [f"Was it {herring}?", f"Did {herring} cause it?"], herring)
        )
    slots += [Slot("claim", f"What is {c.id} based on?", [f"What is the claim '{c.text}' based on?"]) for c in b.claims]
    return slots


_WHY = re.compile(r"\b(why|cause[sd]?|caused|explain\w*|driv\w*)\b", re.IGNORECASE)
_NOISE = re.compile(r"\b(noise|normal variation|random|fluke|seasonal\w*|always lower)\b", re.IGNORECASE)


def coverage(questions: list[str], herring: str | None) -> dict[str, bool]:
    """The model's own proposals alone (7.3): a cause question, a noise question, one naming the red herring."""
    text = "\n".join(questions)
    named = bool(herring) and re.search(rf"(?<![\w-]){re.escape(herring or '')}(?![\w-])", text, re.I) is not None
    return {"cause": bool(_WHY.search(text)), "noise": bool(_NOISE.search(text)), "red_herring": named}


def _pack_text(store: EvidenceStore) -> str:
    return "\n\n".join(ev.result for ev in store.items.values())


def _brief_text(b: briefs.Brief) -> str:
    return wrap("brief", b.body.strip())


def propose_prompt(b: briefs.Brief, store: EvidenceStore) -> str:
    """The first prep message, the one that carries the brief (also printed by present_attack_worksheet.py --show)."""
    return (
        f"Metric {b.metric}, period_a {b.period_a}, period_b {b.period_b}.\n\nEvidence pack:\n{_pack_text(store)}\n\n"
        f"The brief:\n{_brief_text(b)}\n\n{PROPOSE.format(n=MAX_MODEL_QUESTIONS)}"
    )


def propose(agent_factory: Callable[[], Any], b: briefs.Brief, store: EvidenceStore) -> tuple[list[str], str]:
    """The model's own proposals (up to 7). Returns (questions, stop reason)."""
    agent = agent_factory()
    result = agent.run(propose_prompt(b, store))
    data = parse_json(result.text) if result.stop_reason == "answered" else None
    raw = data.get("questions") if isinstance(data, dict) else data
    qs = [q.strip() for q in raw or [] if isinstance(q, str) and q.strip()]
    return [q[:300] for q in qs][:MAX_MODEL_QUESTIONS], result.stop_reason


def drafts(
    agent_factory: Callable[[], Any], b: briefs.Brief, store: EvidenceStore, slots: list[Slot]
) -> tuple[dict[str, cards.Draft], str]:
    agent = agent_factory()
    listed = "\n".join(f"Q{i}: {wrap('question', s.question)}" for i, s in enumerate(slots, 1))
    claims = "\n".join(f"{c.id}: {wrap('claim', c.text)}" for c in b.claims) or "(none)"
    prompt = (
        f"Metric {b.metric}, period_a {b.period_a}, period_b {b.period_b}.\n\nEvidence pack:\n{_pack_text(store)}\n\n"
        f"The brief's claims:\n{claims}\n\nThe questions:\n{listed}\n\n"
        f"You may make up to {PREP_TOOL_BUDGET} more tool calls. {DRAFT_FORMAT} Put them in "
        '{"answers": [...]}.'
    )
    result = agent.run(prompt)
    data = parse_json(result.text) if result.stop_reason == "answered" else None
    items = data.get("answers") if isinstance(data, dict) else data
    out: dict[str, cards.Draft] = {}
    for item in items if isinstance(items, list) else []:
        if isinstance(item, dict) and isinstance(item.get("id"), str):
            out[item["id"].strip().upper()] = cards.Draft.from_json(item, json.dumps(item, ensure_ascii=False))
    return out, result.stop_reason


# --- 5. the sheet -----------------------------------------------------------------------------------------------


def sheet_folder(out_dir: Path, name: str, forbidden: list[Path]) -> Path:
    if not NAME.fullmatch(name):
        raise PresentError(f"--name must be a-z, 0-9, _ and - (at most 40), not {name!r}")
    folder = (Path(out_dir) / name).resolve()
    for f in forbidden:
        root = Path(f).resolve()
        if folder == root or folder.is_relative_to(root) or root.is_relative_to(folder):
            raise PresentError("the cue sheet must live outside the workspace, the brief's folder and the data folder")
    return folder


def markdown(sheet: dict[str, Any]) -> str:
    b = sheet["brief"]
    lines = [
        f"# Cue sheet: {sheet['name']}",
        "",
        f"Dataset `{sheet['dataset']['name']}` (sha256 {sheet['dataset']['sha256'][:12]}), {b['metric']} "
        f"{b['period_a']} vs {b['period_b']}; mode fingerprint `{sheet['fingerprint']['sha']}`; {sheet['created']}.",
        "Labels come from the tools' stored results, never from the model. Needs checking = don't state it as fact.",
        "",
    ]
    for i, c in enumerate(sheet["cards"], 1):
        card = cards.Card.from_json(c)
        lines += ["```", f"Q{i}. " + card.render(), "```", ""]
    if sheet["skipped"]:
        lines += ["Pack calls skipped: " + "; ".join(sheet["skipped"]), ""]
    cov = sheet["model_coverage"]
    lines.append(
        "The model's own proposals covered: "
        + ", ".join(f"{k} {'yes' if v else 'no'}" for k, v in cov.items())
        + " (the cause and noise slots are filled by code, so the sheet always has them)."
    )
    return "\n".join(lines) + "\n"


def prep(
    llm: ChatModel,
    provider: str,
    model: str,
    data_folder: Path,
    dataset: str,
    brief_path: Path,
    out_dir: Path,
    name: str | None = None,
    workspace: Path | None = None,
    tracer: Tracer | None = None,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> Path:
    """Write presentations/<name>/sheet.json and sheet.md; returns the folder."""
    from kestrel.data.engine import DataError

    b = briefs.parse(brief_path)
    try:
        cols, day0, last = columns_of(data_folder, dataset, b.metric)
    except DataError as e:
        raise PresentError(str(e)) from None
    dimensions = briefs.validate(b, cols, day0, last)
    name = name or b.folder.name.lower()
    folder = sheet_folder(out_dir, name, [p for p in (workspace, b.folder, data_folder) if p is not None])
    tracer = tracer or PresentTracer()

    store = EvidenceStore(data_folder, "P")
    skipped = evidence_pack(store, dataset, b, dimensions)
    pack_ids = list(store.items)
    registry = build_registry(store, b.folder)

    def agent() -> Any:
        return make_agent(llm, registry, PREP_PROMPT, "brief", PREP_STEPS, tracer)

    herring = red_herring(store)
    slots = code_slots(b, herring)
    store.budget = 0  # proposing needs no tool
    proposed, propose_stop = propose(agent, b, store)
    seen = {s.question.lower() for s in slots}
    model_slots = [Slot("model", q) for q in proposed if q.lower() not in seen]
    all_slots = slots + model_slots
    store.budget = PREP_TOOL_BUDGET
    drafted, draft_stop = drafts(agent, b, store, all_slots)

    built = []
    for i, slot in enumerate(all_slots, 1):
        d = drafted.get(f"Q{i}", cards.Draft())
        fixed_kind = slot.kind if slot.kind in ("cause", "noise", "red_herring") else None
        card = cards.build(slot.question, d, store.items, kind=fixed_kind, candidate=slot.candidate, fallback=pack_ids)
        card.variants = slot.variants
        built.append(card)

    sheet = {
        "version": SHEET_VERSION,
        "name": name,
        "created": now().isoformat(timespec="seconds"),
        "fingerprint": fingerprint(provider, model),
        "dataset": {"name": dataset, "sha256": dataset_sha(data_folder, dataset)},
        "brief": {
            "file": b.path.name,
            "folder": str(b.folder),
            "sha256": b.sha256,
            "metric": b.metric,
            "period_a": b.period_a,
            "period_b": b.period_b,
            "dimensions": dimensions,
            "claims": [c.id for c in b.claims],
        },
        "evidence": [ev.to_json() for ev in store.items.values()],
        "skipped": skipped,
        "red_herring": herring,
        "model_questions": proposed,
        "model_coverage": coverage(proposed, herring),
        "stops": {"propose": propose_stop, "drafts": draft_stop},
        "cards": [c.to_json() for c in built],
    }
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "sheet.json").write_text(json.dumps(sheet, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    (folder / "sheet.md").write_text(markdown(sheet), encoding="utf-8")
    return folder


def load_sheet(folder: Path) -> tuple[dict[str, Any], dict[str, Evidence]]:
    path = Path(folder) / "sheet.json"
    if not path.is_file():
        raise PresentError(f"no cue sheet at {path}; run `kestrel present prep` first")
    sheet = json.loads(path.read_text(encoding="utf-8"))
    if sheet.get("version") != SHEET_VERSION:
        raise PresentError(f"the sheet is format {sheet.get('version')!r}; this version reads {SHEET_VERSION!r}")
    try:
        store = {e["id"]: Evidence.from_json(e) for e in sheet["evidence"]}
    except (KeyError, ValueError) as e:
        raise PresentError(f"the sheet's evidence doesn't check out: {e}") from None
    return sheet, store
