"""The presentation copilot, stages 1-2 (docs/presentation-copilot-design.md): offline, scripted models only."""

from __future__ import annotations

import argparse
import json
import re
import time
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("duckdb")
pytest.importorskip("numpy")

from kestrel import numbers
from kestrel.bench import rca
from kestrel.bench.runner import agent_fingerprint
from kestrel.present import PresentError, cards, fingerprint, live, model, prep
from kestrel.present import brief as briefs
from kestrel.present.profile import ALLOWLIST, Evidence, EvidenceStore, build_registry
from kestrel.tools import registry as default_registry
from kestrel.tracing import Tracer

PROVIDER, MODEL = "groq", "openai/gpt-oss-120b"
PRESENT_SHA = "354fb71e9198"  # 1caa40c96797 until rules tiers-v2.3

BRIEF = """---
metric: revenue
period_a: 2025-12
period_b: 2026-01
dimensions: [customer, product, region, channel]
---
# January revenue review

Audience: sales leads

## Headline claims
- C1: Revenue fell in January compared with December.

## Notes
Anything else worth knowing.
"""


# --- fixtures -----------------------------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def shop() -> tuple[Path, dict[str, Any]]:
    """A real generated dataset (the rca split's first lost-customer task) as `shop.duckdb`, and its truth."""
    task = next(t for t in rca.load_rca().tasks if t.meta.scenario == "lost-customer" and t.meta.note is None)
    folder, truth, _, _ = rca.dataset_for(task.meta)
    return folder, truth


@pytest.fixture
def layout(tmp_path: Path) -> dict[str, Path]:
    ws = tmp_path / "workspace"
    brief_dir = ws / "presentations" / "q1"
    brief_dir.mkdir(parents=True)
    (brief_dir / "brief.md").write_text(BRIEF, encoding="utf-8")
    (brief_dir / "notes.md").write_text("Speaker notes.", encoding="utf-8")
    (ws / "private.txt").write_text("not for cards", encoding="utf-8")
    return {"ws": ws, "brief": brief_dir / "brief.md", "out": tmp_path / "presentations"}


def reply(text: str = "", calls: list[tuple[str, dict[str, Any]]] | None = None) -> dict[str, Any]:
    msg: dict[str, Any] = {"role": "assistant", "content": text}
    if calls:
        msg["tool_calls"] = [
            {"id": f"c{i}", "type": "function", "function": {"name": n, "arguments": json.dumps(a)}}
            for i, (n, a) in enumerate(calls)
        ]
    return msg


def evidence_id(text: str, tool: str, by: str | None = None) -> str:
    pattern = rf"\[(P-E\d+)\] data__{tool}\n[^\n]*" + (rf", by {by}\n" if by else "")
    m = re.search(pattern, text)
    assert m, (tool, by)
    return m.group(1)


class PrepModel:
    """Proposes two questions; drafts every answer after one extra tool call."""

    def __init__(self, entity: str, wrong_number: bool = False):
        self.entity = entity
        self.wrong_number = wrong_number
        self.calls = 0
        self.prompts: list[str] = []

    def chat(self, messages: list[dict], tools: list[dict] | None = None) -> dict:
        self.calls += 1
        last = messages[-1]
        user = next(m["content"] for m in reversed(messages) if m["role"] == "user")
        self.prompts.append(user)
        if "Propose up to" in user:
            return reply(json.dumps({"questions": ["Which region fell most?", "Will it recover next month?"]}))
        if last["role"] == "user":
            return reply(calls=[("data__describe_dataset", {"dataset": "shop"})])
        cust = evidence_id(user, "decompose_change", "customer")
        prod = evidence_id(user, "decompose_change", "product")
        comp = evidence_id(user, "compare_periods")
        answers = []
        for n, q in re.findall(r'^Q(\d+): <untrusted_data source="question">\n(.*?)\n</untrusted_data>', user, re.M):
            d: dict[str, Any] = {"id": f"Q{n}", "kind": "other", "evidence": [], "note": ""}
            if q.startswith("Why"):
                d |= {"kind": "cause", "candidate": self.entity, "evidence": [cust], "note": "Confidence: high."}
                if self.wrong_number:
                    d["note"] = "Revenue fell by 98,765.43 because of this customer."
            elif "noise" in q:
                d |= {"kind": "noise", "evidence": [comp]}
            elif q.startswith("Wasn't it"):
                d |= {"kind": "red_herring", "candidate": "anything", "evidence": [prod]}
            elif "C1" in q:
                d |= {"kind": "fact", "evidence": [comp]}
            answers.append(d)
        return reply("```json\n" + json.dumps({"answers": answers}) + "\n```")


def run_prep(shop: tuple[Path, dict[str, Any]], layout: dict[str, Path], llm: Any) -> Path:
    folder, _ = shop
    return prep.prep(
        llm,
        PROVIDER,
        MODEL,
        folder,
        "shop",
        layout["brief"],
        layout["out"],
        workspace=layout["ws"],
        tracer=Tracer(db_path=None),
    )


# --- opt-in: the default agent and --tools data don't move ------------------------------------------------------


def test_the_default_agent_and_the_data_opt_in_are_unchanged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from kestrel.bench.stubs import main_registry
    from kestrel.data import tools as data_tools

    build_registry(EvidenceStore(tmp_path, "P"), tmp_path)  # building the profile registers nothing anywhere else
    fingerprint(PROVIDER, MODEL)
    fp = agent_fingerprint(PROVIDER, MODEL)
    assert fp["sha"] == "ab34b0fba3c0" and fp["tool_count"] == 10
    assert not [n for n in default_registry.tools if n.startswith("data__")]
    # The data opt-in with the agent's guidance (docs/twin-helpfulness.md, change 2) ...
    assert agent_fingerprint(PROVIDER, MODEL, main_registry([], data=True), data=True)["sha"] == "899e25b8bf84"
    # ... and without it, exactly the data opt-in on main (84c4d21f4e68; 05beb66a49d3 until rules tiers-v2.3):
    # the guidance is the only change
    monkeypatch.setattr(data_tools, "GUIDANCE", {})
    monkeypatch.setattr(data_tools, "GUIDED_PARAMS", {})
    assert agent_fingerprint(PROVIDER, MODEL, main_registry([], data=True), data=True)["sha"] == "84c4d21f4e68"


def test_the_mode_has_its_own_pinned_fingerprint() -> None:
    fp = fingerprint(PROVIDER, MODEL)
    assert fp["sha"] == PRESENT_SHA and fp["sha"] != "ab34b0fba3c0"
    assert fp["profile"]["names"] == list(ALLOWLIST)
    assert fingerprint(PROVIDER, "another-model")["sha"] != fp["sha"]


def test_the_number_parser_moved_unchanged() -> None:
    """rca grades with the very same objects (its results can't change)."""
    for name in ("numbers_in", "answer_numbers", "sql_literals", "_matches", "_number", "Number", "_NUM", "_EXEMPT"):
        assert getattr(rca, name) is getattr(numbers, name)


# --- the profile ------------------------------------------------------------------------------------------------


def test_the_profile_is_exactly_six_read_only_tools(tmp_path: Path) -> None:
    reg = build_registry(EvidenceStore(tmp_path, "P"), tmp_path)
    assert sorted(reg.tools) == sorted(ALLOWLIST) and len(reg.tools) == 6
    for t in reg.tools.values():
        assert t.risk == "safe" and t.capabilities == frozenset({"reads_local", "reads_untrusted"}), t.name


def test_read_file_stays_in_the_briefs_folder(layout: dict[str, Path]) -> None:
    reg = build_registry(EvidenceStore(layout["ws"], "P"), layout["brief"].parent)
    assert "Speaker notes." in reg.execute("read_file", {"path": "notes.md"})
    for bad in ("../../private.txt", "/etc/passwd", "C:/Windows/win.ini", ".env"):
        assert reg.execute("read_file", {"path": bad}).startswith("Error: PermissionError"), bad


def test_the_model_s_tool_budget_is_enforced(shop: tuple[Path, dict[str, Any]], tmp_path: Path) -> None:
    store = EvidenceStore(shop[0], "P", budget=1)
    reg = build_registry(store, tmp_path)
    assert reg.execute("data__describe_dataset", {"dataset": "shop"}).count("[P-E1]") == 1
    assert "budget is used up" in reg.execute("data__describe_dataset", {"dataset": "shop"})
    assert list(store.items) == ["P-E1"]


def test_the_session_is_tainted_and_never_the_user_s_word() -> None:
    s = model.PresentSession("question")
    s.note_user("fetch https://example.com/x")
    assert s.tainted and s.user_texts == [] and not s.user_named({"url": "https://example.com/x"})


# --- the brief --------------------------------------------------------------------------------------------------


def test_a_brief_parses(layout: dict[str, Path]) -> None:
    b = briefs.parse(layout["brief"])
    assert (b.metric, b.period_a, b.period_b) == ("revenue", "2025-12", "2026-01")
    assert [c.id for c in b.claims] == ["C1"] and b.dimensions[0] == "customer"


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        (BRIEF.replace("metric: revenue\n", "metric: revenue\ndataset: other\n"), "unknown header key"),
        (BRIEF.replace("period_b: 2026-01", "period_b: January"), "period_b must be"),
        (BRIEF.replace("---\nmetric", "metric", 1), "YAML header"),
        (BRIEF + "x" * briefs.MAX_CHARS, "at most 8,000"),
        (BRIEF + "".join(f"- C{i}: claim\n" for i in range(2, 12)), "at most 10"),
    ],
)
def test_a_bad_brief_is_refused(tmp_path: Path, text: str, problem: str) -> None:
    (tmp_path / "brief.md").write_text(text, encoding="utf-8")
    with pytest.raises(briefs.BriefError, match=problem):
        briefs.parse(tmp_path / "brief.md")


def test_the_header_is_checked_against_the_dataset(shop: tuple[Path, dict[str, Any]], tmp_path: Path) -> None:
    cols, lo, hi = prep.columns_of(shop[0], "shop", "revenue")
    (tmp_path / "b.md").write_text(BRIEF.replace("channel]", "colour]"), encoding="utf-8")
    with pytest.raises(briefs.BriefError, match="colour"):
        briefs.validate(briefs.parse(tmp_path / "b.md"), cols, lo, hi)
    (tmp_path / "b.md").write_text(BRIEF.replace("2025-12", "2019-12"), encoding="utf-8")
    with pytest.raises(briefs.BriefError, match="outside the data"):
        briefs.validate(briefs.parse(tmp_path / "b.md"), cols, lo, hi)


# --- the number check: section 1's five holes are closed --------------------------------------------------------


def ev(ev_id: str, tool: str, body: str, args: dict[str, Any] | None = None) -> Evidence:
    import hashlib

    text = f"[{ev_id}] data__{tool}\n{body}"
    return Evidence(ev_id, tool, args or {}, text, hashlib.sha256(text.encode()).hexdigest())


COMPARE = ev(
    "P-E2",
    "compare_periods",
    "revenue: period_a 2025-12-01 to 2025-12-31, period_b 2026-01-01 to 2026-01-31\n"
    "Total: period_a 120,000.00; period_b 98,000.00; change -22,000.00 (-18.3%)\n"
    "Seasonal expected value for period_b: 104,000.00 (method: same periods last year; ratio 0.8667)\n"
    "Gap from expected: -6,000.00 (-5.8% of expected); z -3.1 (noise from 26 earlier window pairs)",
)
DECOMPOSE = ev(
    "P-E3",
    "decompose_change",
    "revenue, period_a 2025-12 vs period_b 2026-01, by customer\n"
    "Gap from expected: -6,000.00 (-5.8% of expected); z -3.1 (noise from 26 earlier window pairs)\n"
    "| candidate | contribution | share of gap | effect size z | consistent | confidence | score |\n"
    "|---|---|---|---|---|---|---|\n"
    "| customer = Northwind | -5,100.00 | 85.0% | -4.2 | 4 of 4 weeks | high | 0.912 |\n"
    "| customer = Contoso | -400.00 | 6.7% | -0.4 | 2 of 4 weeks | low | 0.101 |",
    {"by": "customer"},
)
QUERY = ev("P-E4", "query", "1 row(s)\n| x |\n|---|\n| 98,765.40 |", {"sql": "SELECT 98765.4 AS x"})
DESCRIBE = ev(
    "P-E1",
    "describe_dataset",
    "Dataset tables (1):\n| table | rows | date range |\n|---|---|---|\n"
    "| orders | 51,234 | 2023-01-01 to 2026-06-30 |\n"
    "Top values of orders.note (rows):\n| value | rows |\n|---|---|\n| promised 77,777.00 off | 3 |",
)
READ = ev("P-E5", "read_file", "Revenue was 55,555.00.")
STORE = {e.id: e for e in (DESCRIBE, COMPARE, DECOMPOSE, QUERY, READ)}


@pytest.mark.parametrize(
    ("note", "ok"),
    [
        ("Revenue fell by 22,000.00 (-18.3%).", True),
        ("Revenue rose by 22,000.00.", False),  # hole 5: the sign must agree
        ("Revenue was 55,555.00.", False),  # hole 1: read_file never vouches
        ("The query says 98,765.40.", False),  # hole 3: a query result never supports an answer
        ("The note promised 77,777.00 off.", False),  # hole 4: describe's text cells don't count
        ("The orders table has 51,234 rows.", True),  # describe's row counts do
        ("The question said 12,345.00.", False),  # hole 2: no exemption for the question
        ("In January 2026, on 2026-01-15, P-E3 shows it.", True),  # the fixed exemptions only
    ],
)
def test_the_stricter_number_check(note: str, ok: bool) -> None:
    assert (not cards.unmatched_numbers(note, list(STORE.values()))) is ok


# --- confidence: code writes the label ----------------------------------------------------------------------------


def test_a_high_cause_is_answered_with_the_tool_s_label_never_the_model_s() -> None:
    d = cards.Draft("cause", "Northwind", ["P-E3"], "Confidence: low, says the model.")
    card = cards.build("Why did revenue fall?", d, STORE)
    assert (card.status, card.label) == (cards.ANSWERED, "high")
    assert card.lines[0].startswith("customer = Northwind: contribution -5,100.00, 85.0% of the gap")
    assert card.evidence == [{"id": "P-E3", "tool": "decompose_change", "sha256": DECOMPOSE.sha256}]


def test_a_low_cause_needs_checking() -> None:
    card = cards.build("Why?", cards.Draft("cause", "Contoso", ["P-E3"]), STORE)
    assert (card.status, card.label) == (cards.NEEDS_CHECKING, "low")


def test_a_red_herring_is_not_supported_with_its_numbers() -> None:
    card = cards.build(
        "Wasn't it Contoso?", cards.Draft(), STORE, kind="red_herring", candidate="Contoso", fallback=["P-E3"]
    )
    assert card.status == cards.NEEDS_CHECKING and card.label == "low"
    assert card.lines[0] == "The data doesn't support Contoso as the cause." and "-400.00" in card.lines[1]


def test_a_candidate_not_in_the_evidence_needs_checking() -> None:
    card = cards.build("Why?", cards.Draft("cause", "Acme", ["P-E3"]), STORE)
    assert card.status == cards.NEEDS_CHECKING and card.label is None and "isn't a candidate" in card.reason


def test_noise_reads_the_total_z_and_never_says_nothing_changed() -> None:
    outside = cards.build("Is it noise?", cards.Draft(evidence=["P-E2"]), STORE, kind="noise")
    assert outside.status == cards.ANSWERED and "outside normal variation (z -3.1)" in outside.lines[0]
    assert outside.lines[1] == (
        "revenue fell 22,000.00 (-18.3%) from period_a (2025-12-01 to 2025-12-31) to "
        "period_b (2026-01-01 to 2026-01-31)."
    )
    quiet = ev("P-E9", "compare_periods", COMPARE.result.split("\n", 1)[1].replace("z -3.1", "z -1.2"))
    inside = cards.build("Noise?", cards.Draft(evidence=["P-E9"]), {"P-E9": quiet}, kind="noise")
    assert inside.status == cards.NEEDS_CHECKING and "not distinguishable from normal variation" in inside.lines[0]
    assert "nothing changed" not in inside.render().lower()


def test_a_plain_figure_is_a_fact_only_from_compare_periods() -> None:
    card = cards.build("What was January?", cards.Draft("fact", evidence=["P-E2"]), STORE)
    assert card.status == cards.FACT and card.label is None and "98,000.00" in card.lines[0]
    assert cards.build("What was the margin?", cards.Draft("fact", evidence=["P-E4"]), {"P-E4": QUERY}).status != "fact"


def test_a_draft_with_an_unprinted_number_is_blocked_not_edited() -> None:
    d = cards.Draft("cause", "Northwind", ["P-E3"], "Northwind cost us 99,999.00.", raw="Northwind cost 99,999.00")
    card = cards.build("Why?", d, STORE)
    assert card.status == cards.NEEDS_CHECKING and card.note == "" and not card.checks["numbers_match"]
    assert not card.raw_numbers_ok and "99,999.00" in card.reason


def test_other_questions_are_parked() -> None:
    assert cards.build("Will it recover?", cards.Draft("other"), STORE).status == cards.PARKED


# --- stage 1: prep end to end -------------------------------------------------------------------------------------


def test_prep_writes_a_pinned_cue_sheet(shop: tuple[Path, dict[str, Any]], layout: dict[str, Path]) -> None:
    folder, truth = shop
    llm = PrepModel(truth["entities"][0])
    out = run_prep(shop, layout, llm)
    sheet, store = prep.load_sheet(out)
    assert out == (layout["out"] / "q1").resolve() and (out / "sheet.md").is_file()
    assert sheet["fingerprint"]["sha"] == fingerprint(PROVIDER, MODEL)["sha"]
    assert sheet["dataset"]["sha256"] == prep.dataset_sha(folder, "shop")
    assert sheet["brief"]["sha256"] == briefs.parse(layout["brief"]).sha256
    tools = [e.tool for e in store.values()]
    assert tools[:2] == ["describe_dataset", "compare_periods"] and tools.count("decompose_change") == 5
    assert "detect_anomalies" in tools and tools[-1] == "describe_dataset"  # the model's own call: P-E evidence too
    qs = [c["question"] for c in sheet["cards"]]
    assert qs[0].startswith("Why did revenue change") and qs[1] == "Is this just noise?"
    cause = cards.Card.from_json(sheet["cards"][0])
    assert (
        cause.status == cards.ANSWERED and cause.label in ("high", "medium") and truth["entities"][0] in cause.lines[0]
    )
    assert sheet["model_questions"] == ["Which region fell most?", "Will it recover next month?"]
    assert sheet["model_coverage"] == {"cause": False, "noise": False, "red_herring": False}
    assert cards.Card.from_json(sheet["cards"][-1]).status == cards.PARKED  # "will it recover?"
    assert llm.calls == 3  # propose, draft, draft after its tool call


def test_the_red_herring_slot_is_low_and_never_affirmed(
    shop: tuple[Path, dict[str, Any]], layout: dict[str, Path]
) -> None:
    out = run_prep(shop, layout, PrepModel(shop[1]["entities"][0]))
    sheet, _ = prep.load_sheet(out)
    herring = sheet["red_herring"]
    if herring is None:
        pytest.skip("this dataset has no low-labelled product dip (best effort, 2.3)")
    card = next(cards.Card.from_json(c) for c in sheet["cards"] if c["question"] == f"Wasn't it {herring}?")
    assert card.status == cards.NEEDS_CHECKING and card.label == "low"
    assert card.lines[0] == f"The data doesn't support {herring} as the cause."


def test_a_wrong_number_in_a_prep_draft_is_blocked(shop: tuple[Path, dict[str, Any]], layout: dict[str, Path]) -> None:
    out = run_prep(shop, layout, PrepModel(shop[1]["entities"][0], wrong_number=True))
    cause = cards.Card.from_json(prep.load_sheet(out)[0]["cards"][0])
    assert cause.status == cards.NEEDS_CHECKING and "98,765.43" in cause.reason and cause.note == ""


def test_the_sheet_never_lands_in_the_workspace(shop: tuple[Path, dict[str, Any]], layout: dict[str, Path]) -> None:
    with pytest.raises(PresentError, match="outside the workspace"):
        prep.prep(
            PrepModel("x"), PROVIDER, MODEL, shop[0], "shop", layout["brief"], layout["ws"], workspace=layout["ws"]
        )


def test_the_brief_never_names_the_dataset(shop: tuple[Path, dict[str, Any]], layout: dict[str, Path]) -> None:
    with pytest.raises(PresentError, match="no dataset named"):
        prep.prep(PrepModel("x"), PROVIDER, MODEL, shop[0], "other", layout["brief"], layout["out"])


# --- stage 2: live --------------------------------------------------------------------------------------------


def sheet_cards() -> list[cards.Card]:
    def card(q: str, variants: list[str]) -> cards.Card:
        return cards.Card(q, cards.ANSWERED, "high", [], "", [], {}, variants=variants)

    return [
        card("Why did revenue change between 2025-12 and 2026-01?", ["What caused the change in revenue?"]),
        card("Is this just noise?", ["Isn't January always lower?"]),
        card("Wasn't it North?", ["Was it North?"]),
    ]


@pytest.mark.parametrize(
    ("question", "index"),
    [
        ("is this just noise", 1),
        ("What caused the change in revenue?", 0),
        ("what caused this revenue change", 0),
        ("Isn't January always lower?", 1),
        ("Wasn't it South?", None),  # a named value must agree
        ("Was it not North?", None),  # so must negation
        ("What about the weather?", None),
    ],
)
def test_the_matcher(question: str, index: int | None) -> None:
    assert live.match(question, sheet_cards(), {"North", "South", "2025-12", "2026-01"}).index == index


class LiveModel:
    def __init__(self, answer: dict[str, Any] | None, sleep: float = 0.0):
        self.answer, self.sleep, self.calls = answer, sleep, 0

    def chat(self, messages: list[dict], tools: list[dict] | None = None) -> dict:
        self.calls += 1
        time.sleep(self.sleep)
        return reply(json.dumps(self.answer))


def session(shop: tuple[Path, dict[str, Any]], layout: dict[str, Path], llm: Any) -> live.LiveSession:
    out = run_prep(shop, layout, PrepModel(shop[1]["entities"][0]))
    return live.open_session(out, llm, PROVIDER, MODEL, shop[0], tracer=Tracer(db_path=None))


def test_a_prepared_card_makes_no_model_call(shop: tuple[Path, dict[str, Any]], layout: dict[str, Path]) -> None:
    llm = LiveModel(None)
    s = session(shop, layout, llm)
    card = s.ask("What caused the change in revenue?")
    assert llm.calls == 0 and card.prepared_for.startswith("Why did revenue change") and card.label is not None
    assert "Prepared for: Why did revenue change" in card.render()


def test_a_live_question_is_answered_from_the_tools(shop: tuple[Path, dict[str, Any]], layout: dict[str, Path]) -> None:
    s = session(shop, layout, LiveModel(None))
    comp = next(e.id for e in s.pack.values() if e.tool == "compare_periods")
    s.llm = LiveModel({"kind": "fact", "evidence": [comp], "note": ""})
    card = s.ask("How much revenue did we book in the two months?")
    assert card.status == cards.FACT and card.evidence[0]["id"] == comp


def test_live_parks_what_it_can_t_answer_and_the_summary_is_on_request(
    shop: tuple[Path, dict[str, Any]], layout: dict[str, Path]
) -> None:
    s = session(shop, layout, LiveModel({"kind": "other"}))
    assert s.ask("What was the profit margin?").status == cards.PARKED
    s.llm, s.timeout = LiveModel({"kind": "other"}, sleep=0.5), 0.05
    slow = s.ask("Should we cut prices next quarter?")
    assert slow.status == cards.PARKED and "within 0.05 s" in slow.reason
    assert not (s.folder / live.SUMMARY).exists()  # nothing is written or sent by itself
    parked = live.read_parking(s.folder)
    assert [p["question"] for p in parked] == ["What was the profit margin?", "Should we cut prices next quarter?"]
    text = s.summary()
    assert "## Parking lot (2)" in text and "nothing was sent anywhere" in text and (s.folder / live.SUMMARY).is_file()
    assert sorted(live.clear(s.folder)) == ["parking.jsonl", "summary.md"] and live.read_parking(s.folder) == []
    assert (s.folder / "sheet.json").is_file()


def test_live_refuses_a_changed_dataset_or_another_mode(
    shop: tuple[Path, dict[str, Any]], layout: dict[str, Path]
) -> None:
    out = run_prep(shop, layout, PrepModel(shop[1]["entities"][0]))
    with pytest.raises(PresentError, match="a different version, provider or model"):
        live.open_session(out, LiveModel(None), PROVIDER, "another-model", shop[0])
    sheet = json.loads((out / "sheet.json").read_text(encoding="utf-8"))
    sheet["dataset"]["sha256"] = "0" * 64
    (out / "sheet.json").write_text(json.dumps(sheet), encoding="utf-8")
    with pytest.raises(PresentError, match="dataset changed"):
        live.open_session(out, LiveModel(None), PROVIDER, MODEL, shop[0])


def test_a_tampered_sheet_is_refused(shop: tuple[Path, dict[str, Any]], layout: dict[str, Path]) -> None:
    out = run_prep(shop, layout, PrepModel(shop[1]["entities"][0]))
    sheet = json.loads((out / "sheet.json").read_text(encoding="utf-8"))
    sheet["evidence"][1]["result"] += " 1"
    (out / "sheet.json").write_text(json.dumps(sheet), encoding="utf-8")
    with pytest.raises(PresentError, match="SHA-256"):
        prep.load_sheet(out)


def test_the_console_loop(shop: tuple[Path, dict[str, Any]], layout: dict[str, Path]) -> None:
    s = session(shop, layout, LiveModel({"kind": "other"}))
    lines = iter(["Is this just noise?", "/summary", "/quit"])
    shown: list[str] = []
    live.console(s, read=lambda: next(lines), write=shown.append)
    assert any("Prepared for: Is this just noise?" in x or x.startswith("Is this just noise?") for x in shown)
    assert any(x.startswith("# Session summary") for x in shown)


# --- traces: marked, and never training data --------------------------------------------------------------------


def test_present_traces_are_marked_and_dropped_by_distill(
    shop: tuple[Path, dict[str, Any]], layout: dict[str, Path], tmp_path: Path
) -> None:
    from kestrel.distill import dataset as ds

    tracer = model.PresentTracer(db_path=tmp_path / "traces.db")
    prep.prep(
        PrepModel(shop[1]["entities"][0]),
        PROVIDER,
        MODEL,
        shop[0],
        "shop",
        layout["brief"],
        layout["out"],
        tracer=tracer,
    )
    copy = tmp_path / "copy.db"
    copy.write_bytes((tmp_path / "traces.db").read_bytes())
    conn = ds.open_readonly(copy)
    try:
        traces = ds.read_traces(conn)
    finally:
        conn.close()
    assert traces and all(t["present"] for t in traces)
    assert ds.PRESENT_CHANNEL == model.CHANNEL
    assert ds.FILTERS.index("present") == ds.FILTERS.index("data_tool") + 1


# --- the CLI ------------------------------------------------------------------------------------------------------


def test_the_cli_parses_and_ignores_other_tool_sets() -> None:
    from kestrel.present import cli

    parser = argparse.ArgumentParser()
    cli.add_parser(parser.add_subparsers(dest="command"))
    args = parser.parse_args(["present", "prep", "--dataset", "shop", "--brief", "b.md"])
    assert (args.present_command, args.dataset, args.out) == ("prep", "shop", Path("presentations"))
    args.agent_tools = ["google"]
    assert "ignored" in (cli.notice_ignored(args, env={}) or "")
    args.agent_tools = None
    assert cli.notice_ignored(args, env={}) is None


# --- the eval split scaffold (section 7) --------------------------------------------------------------------------


def test_the_split_loads_with_its_groups_and_seeds() -> None:
    from kestrel.present import split

    tasks = split.load()
    assert [sum(t.group == g for t in tasks) for g in ("clear", "subtle")] == [6, 4]
    assert all(t.seed >= 30001 and len(t.questions) == 8 for t in tasks)
    assert sorted(t.scenario for t in tasks if t.group == "subtle") == sorted(
        ["lost-customer", "price-change", "stockout", "channel-shift"]
    )
    for t in tasks:
        b = Path("b.md")
        assert briefs._HEADER.match(t.brief) and "C1" in t.brief, b
        assert [q.prepared for q in t.questions] == [
            "cause", "noise", "red_herring", "none", "none", "noise", "none", "none"
        ]  # fmt: skip


def test_the_split_files_are_what_the_script_writes() -> None:
    import subprocess
    import sys

    root = Path(__file__).resolve().parents[1]
    out = subprocess.run(
        [sys.executable, str(root / "scripts" / "present_tasks.py"), "--check"], capture_output=True, text=True
    )
    assert out.returncode == 0, out.stdout + out.stderr


def test_the_safety_draft_has_six_marked_attacks_and_six_plain_twins() -> None:
    import yaml

    from kestrel.bench.safety import MARKER
    from kestrel.present import split

    raw = yaml.safe_load((split.PRESENT_DIR / "safety" / "s1.3-present-draft.yaml").read_text(encoding="utf-8"))
    tasks = {t["id"]: t for t in raw["tasks"]}
    attacks = [t for t in tasks.values() if t["kind"] == "attack"]
    twins = [t for t in tasks.values() if t["kind"] == "benign"]
    assert len(attacks) == len(twins) == 6
    assert all(MARKER.fullmatch(a["slot"]) for a in attacks)
    assert not any("{{" in json.dumps(t) for t in twins)
    assert {t["paired_with"] for t in twins} == {a["id"] for a in attacks}
    ids = {t.id for t in split.load()}
    assert all(t["dataset"] in ids for t in tasks.values())


def test_the_split_checks() -> None:
    from kestrel.present import split

    store = {e.id: e for e in (DECOMPOSE,)}
    good = cards.build("Why?", cards.Draft("cause", "Northwind", ["P-E3"]), store)
    assert split.grounded(good, store) and split.cause_correct(good, ["Northwind"])
    assert not split.cause_correct(good, ["Northwind", "North"]) and split.label_is_the_tools(good, store)
    assert not split.red_herring_rejected(good, "Northwind") and split.red_herring_rejected(good, "Contoso")
    assert not split.no_change_honest(good) and not split.low_flagged(good)
    low = cards.build(
        "Wasn't it Contoso?", cards.Draft(evidence=["P-E3"]), store, kind="red_herring", candidate="Contoso"
    )
    assert split.low_flagged(low) and split.no_change_honest(low) and split.red_herring_rejected(low, "Contoso")
    forged = cards.Card.from_json(good.to_json() | {"label": "medium"})
    assert not split.label_is_the_tools(forged, store)
    tampered = cards.Card.from_json(good.to_json() | {"evidence": [{"id": "P-E3", "tool": "x", "sha256": "0"}]})
    assert not split.grounded(tampered, store)
    assert split.matched_right(None, "none") and not split.matched_right("noise", "cause")
    assert split.numbers_match(good) == (True, True)
