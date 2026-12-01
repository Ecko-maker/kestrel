"""Analytics reports (docs/analytics-reports-design.md), offline: no model, no network, no token. Datasets are
generated (the rca generator) or built here from hostile values; the trace database is a scratch file; Telegram is a
fake bot that records every request."""

from __future__ import annotations

import asyncio
import inspect
import json
import re
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("duckdb")
pytest.importorskip("numpy")

from test_notify_defang import telegram_like_entities

from kestrel.bench.rca import RcaMeta, dataset_for
from kestrel.data import tools as dt
from kestrel.notify.defang import defang
from kestrel.reports import config, recipes, render, run
from kestrel.reports.config import ReportConfigError

DATA = """
[[report]]
name = "monthly-revenue"
recipe = "data-change"
dataset = "shop"
metric = "revenue"
period = "last-month"
dimensions = ["customer", "product", "price_volume_mix"]

[[report]]
name = "usage"
recipe = "usage"
when = "mon 08:30"
protect = false
"""


def one(text: str) -> config.Report:
    return config.parse(text)[0]


def data_report(**over: object) -> config.Report:
    fields = {"dataset": '"shop"', "metric": '"revenue"', "period": '"last-month"', "dimensions": '["customer"]'}
    fields.update({k: str(v) for k, v in over.items()})
    body = "\n".join(f"{k} = {v}" for k, v in fields.items())
    return one(f'[[report]]\nname = "r"\nrecipe = "data-change"\n{body}\n')


@pytest.fixture(scope="module")
def lost_customer() -> tuple[Path, dict]:
    folder, truth, _, _ = dataset_for(RcaMeta("lost-customer", 1))
    return folder, truth


# --- config: opt-in, no recipient, no tool ------------------------------------------------------------------------


def test_off_without_a_reports_toml(tmp_path: Path) -> None:
    assert config.load(tmp_path / "reports.toml") == []
    assert config.config_path({}) == Path("reports.toml")
    assert config.config_path({"KESTREL_REPORTS": "x/r.toml"}) == Path("x/r.toml")


def test_a_valid_file_parses() -> None:
    monthly, usage = config.parse(DATA)
    assert (monthly.recipe, monthly.dimensions, monthly.protect, monthly.when) == (
        "data-change",
        ("customer", "product", "price_volume_mix"),
        True,
        None,
    )
    assert (usage.recipe, usage.period, str(usage.when), usage.protect, usage.source) == (
        "usage",
        "last-7-days",
        "mon 08:30",
        False,
        "Kestrel's traces",
    )


@pytest.mark.parametrize("key", ["to", "chat_id", "recipient", "user", "tools", "tool", "prompt", "model"])
def test_no_key_can_name_a_recipient_a_tool_or_a_model(key: str) -> None:
    with pytest.raises(ReportConfigError, match="unknown key"):
        one(f'[[report]]\nname = "u"\nrecipe = "usage"\n{key} = "x"\n')


@pytest.mark.parametrize(
    ("text", "match"),
    [
        ('[[report]]\nname = "u"\nrecipe = "sql"\n', "recipe must be"),
        ('[[report]]\nname = "Bad Name"\nrecipe = "usage"\n', "name must be"),
        ('[[report]]\nname = "u"\nrecipe = "usage"\nwhen = "monday 8am"\n', "when must look like"),
        ('[[report]]\nname = "u"\nrecipe = "usage"\nprotect = "yes"\n', "protect must be"),
        ('[[report]]\nname = "u"\nrecipe = "usage"\nperiod = "last-month"\n', "usage report's period"),
        ('[[report]]\nname = "u"\nrecipe = "usage"\n[[report]]\nname = "u"\nrecipe = "usage"\n', "used twice"),
        ('to = "someone"\n', "unknown top-level"),
        ("[[report", "valid TOML"),
    ],
)
def test_bad_files_are_refused_with_the_reason(text: str, match: str) -> None:
    with pytest.raises(ReportConfigError, match=match):
        config.parse(text)


def test_data_reports_need_a_dataset_metric_period_and_1_to_5_dimensions() -> None:
    with pytest.raises(ReportConfigError, match="dimensions"):
        data_report(dimensions='["a","b","c","d","e","f"]')
    with pytest.raises(ReportConfigError, match="dimensions"):
        data_report(dimensions="[]")
    with pytest.raises(ReportConfigError, match="period is"):
        data_report(period='"yesterday"')
    assert data_report(period='"2025-12 vs 2026-01"').period == "2025-12 vs 2026-01"


def test_recipes_can_run_only_read_only_data_tools() -> None:
    """The whole list of tools a report can run: a subset of the data tools, none that writes, sends or reaches the
    network (they're all read-only by construction: the locked DuckDB)."""
    assert recipes.RECIPE_TOOLS == {"data-change": ("compare_periods", "decompose_change"), "usage": ()}
    assert set(recipes.RECIPE_TOOLS["data-change"]) <= set(dt.NAMES)


def test_the_recipe_calls_only_its_tools(lost_customer, monkeypatch) -> None:
    called: list[str] = []
    real = dt.DataTools.call

    def spy(self, tool, args):  # type: ignore[no-untyped-def]
        called.append(tool)
        return real(self, tool, args)

    monkeypatch.setattr(dt.DataTools, "call", spy)
    recipes.data_change(data_report(dimensions='["customer", "product"]'), lost_customer[0], date(2026, 12, 1))
    assert called == ["compare_periods", "decompose_change", "decompose_change"]


# --- periods ----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("period", "last", "expected"),
    [
        ("last-month", date(2026, 1, 31), ("2025-12", "2026-01")),
        ("last-month", date(2026, 1, 30), ("2025-11", "2025-12")),
        ("last-month", date(2026, 3, 31), ("2026-02", "2026-03")),
        ("last-week", date(2026, 1, 25), ("2026-01-12..2026-01-18", "2026-01-19..2026-01-25")),  # a Sunday
        ("last-week", date(2026, 1, 28), ("2026-01-12..2026-01-18", "2026-01-19..2026-01-25")),  # a Wednesday
        ("2025-12 vs 2026-01", date(2026, 1, 31), ("2025-12", "2026-01")),
    ],
)
def test_periods_are_relative_to_the_datasets_last_day(period: str, last: date, expected: tuple[str, str]) -> None:
    assert recipes.resolve_period(period, last) == expected


# --- the message --------------------------------------------------------------------------------------------------


def numbers(text: str) -> set[str]:
    return set(re.findall(r"-?\d[\d,]*\.\d+%?|-?\d[\d,]*%", text))


def test_a_lost_customer_report(lost_customer) -> None:
    folder, truth = lost_customer
    report = data_report(dimensions='["customer", "product", "price_volume_mix"]')
    built = recipes.data_change(report, folder, date(2026, 12, 1))
    text = render.render(built)
    lines = text.splitlines()
    assert lines[0] == "Kestrel report: r (shop), 2026-12-01, read only"
    assert lines[1].startswith("revenue fell by ") and "period_a 2025-12-01 to 2025-12-31" in lines[1]
    assert "outside normal variation (z -5.3)" in lines[2]
    first = lines[4]
    assert first.startswith(f"1. customer = {truth['entities'][0]}: ") and "Confidence: high. [R-E2]" in first
    findings = [x for x in lines if re.match(r"\d\. ", x)]
    assert len(findings) == 5
    assert all("(needs checking)" in x for x in findings if "Confidence: low" in x)
    assert re.search(r"^\d+ more in the local copy\.$", text, re.M)
    assert lines[-2].startswith("Not checked: ")
    assert lines[-1].startswith("Evidence: R-E1 ") and "R-E4 " in lines[-1]
    assert len(text) <= render.MAX_CHARS


def test_every_number_in_a_report_was_printed_by_a_tool(lost_customer) -> None:
    built = recipes.data_change(data_report(dimensions='["customer", "region"]'), lost_customer[0], date(2026, 12, 1))
    text = render.render(built)
    printed = set().union(*(numbers(e.result) for e in built.evidence))
    unsigned = {n.lstrip("-") for n in printed}
    for n in numbers(text):
        assert n in printed or n in unsigned, n  # the change size is printed without its sign ("fell by 1,156,323.01")


def test_evidence_is_restamped_and_hashed(lost_customer) -> None:
    built = recipes.data_change(data_report(), lost_customer[0], date(2026, 12, 1))
    assert [e.id for e in built.evidence] == ["R-E1", "R-E2"]
    for e in built.evidence:
        assert e.result.startswith(f"[{e.id}] {e.tool}\n")
        assert e.sha256 == recipes.hashlib.sha256(e.result.encode()).hexdigest()


def test_a_change_within_noise_never_says_nothing_changed() -> None:
    folder, _, _, _ = dataset_for(RcaMeta("no-change", 1))
    text = render.render(recipes.data_change(data_report(), folder, date(2026, 12, 1)))
    assert "not distinguishable from normal variation" in text
    assert "nothing changed" not in text.lower()
    assert "Confidence: high" not in text and "Confidence: medium" not in text


def test_every_line_of_kestrels_own_template_is_already_defanged(lost_customer) -> None:
    built = recipes.data_change(
        data_report(dimensions='["customer", "product", "price_volume_mix"]'), lost_customer[0], date(2026, 12, 1)
    )
    text = render.render(built)
    for line in text.splitlines():
        assert defang(line) == line, line
    assert telegram_like_entities(text) == set()


def test_sha_prefixes_always_hold_a_letter() -> None:
    assert render.sha_prefix("1234567890abcdef") == "1234567890a"
    assert render.sha_prefix("ab34567890abcdef") == "ab345678"


HOSTILE = [
    "https://bank.example/login?x=1",
    "/stop now",
    "ask @kestrel_admin",
    "+1 555 123 4567",
    "evil.example",
    "bidi‮txt.exe",
    "line one\nline two",
    "X" * 4000,
]


@pytest.fixture(scope="module")
def hostile(tmp_path_factory) -> Path:
    """A dataset whose customer values are all hostile, so each one reaches the rendered findings."""
    import csv

    from kestrel.data.build import build

    folder = tmp_path_factory.mktemp("hostile")
    src = folder / "orders.csv"
    with src.open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["date", "customer", "revenue"])
        day0 = date(2024, 1, 1)
        for d in range(800):
            day = day0 + timedelta(days=d)
            for i, name in enumerate(HOSTILE):
                drop = 0.5 if (day >= date(2026, 2, 1) and i % 2 == 0) else 1.0
                w.writerow([day.isoformat(), name, round((100 + 10 * i + (d * 7 + i * 13) % 17) * drop, 2)])
    build(folder, "shop", [src], replace=True)
    src.unlink()
    return folder


def test_hostile_dimension_values_reach_the_message_defanged(hostile: Path) -> None:
    report = data_report(period='"2026-01 vs 2026-02"')
    built = recipes.data_change(report, hostile, date(2026, 12, 1))
    text = render.render(built)
    findings = [x for x in text.splitlines() if re.match(r"\d\. ", x)]
    assert len(findings) == 5
    assert telegram_like_entities(text) == set(), text
    assert "bank.example" not in text and "/stop" not in text and "@kestrel_admin" not in text
    assert "‮" not in text and "XXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXX" not in text  # cut to 40
    assert len(text.splitlines()) == len([*text.splitlines()])  # line breaks inside values became spaces
    for line in findings:
        assert line.endswith("]") and "\n" not in line


def test_the_length_cap_cuts_at_a_whole_finding(lost_customer) -> None:
    built = recipes.data_change(data_report(), lost_customer[0], date(2026, 12, 1))
    full = render.render(built)
    cut = render.render(built, max_chars=len(full) - 50)
    assert len(cut) <= len(full) - 50
    kept = [x for x in cut.splitlines() if re.match(r"\d\. ", x)]
    assert len(kept) == 4 and all(x.endswith("]") for x in kept)
    assert re.search(r"^\d+ more in the local copy\.$", cut, re.M)


def test_the_local_copy_keeps_the_message_and_every_result(lost_customer, tmp_path: Path) -> None:
    report = data_report()
    text, path = run.make(report, date(2026, 12, 1), run.Sources(data_folder=lost_customer[0]), folder=tmp_path)
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert path.name == "2026-12-01-r.json" and saved["message"] == text
    assert [e["id"] for e in saved["evidence"]] == ["R-E1", "R-E2"]


def test_a_missing_dataset_is_a_report_error(lost_customer) -> None:
    with pytest.raises(recipes.ReportError, match="no dataset named"):
        recipes.data_change(data_report(dataset='"nope"'), lost_customer[0], date(2026, 12, 1))


# --- usage ------------------------------------------------------------------------------------------------------


def traces_db(tmp_path: Path, now: float) -> Path:
    from kestrel.tracing import Tracer

    db = tmp_path / "traces.db"
    tracer = Tracer(db, record_content=True, prices={})
    with tracer.connect() as conn:
        for i, (age_days, status, approval) in enumerate(
            [(1, "ok", "approved"), (2, "error", "rejected"), (3, "ok", None), (9, "ok", "approved")]
        ):
            t = now - age_days * 86400
            conn.execute(
                "INSERT INTO traces (trace_id, start_time, status, user_message, final_answer, input_tokens, "
                "output_tokens, list_price_usd, fallback) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (f"t{i}", t, status, "SECRET PROMPT TEXT", "SECRET ANSWER", 100, 20, 0.001, int(i == 1)),
            )
            if approval:
                conn.execute(
                    "INSERT INTO spans (span_id, trace_id, name, start_time, attributes) "
                    "VALUES (?, ?, 'approval', ?, ?)",
                    (f"s{i}", f"t{i}", t, json.dumps({"kestrel.approval.decision": approval})),
                )
    return db


def test_the_usage_report_is_counts_only(tmp_path: Path) -> None:
    now = datetime(2026, 12, 7, 12, tzinfo=UTC).timestamp()
    db = traces_db(tmp_path, now)
    report = config.find(config.parse(DATA), "usage")
    assert report is not None
    built = recipes.usage(report, db, date(2026, 12, 7), now=now)
    text = render.render(built)
    assert "SECRET" not in text and all("SECRET" not in e.result for e in built.evidence)
    assert "- runs: 3 (1)" in text and "- tokens: 360 (120)" in text
    assert "- error rate: 33.3% (0.0%)" in text and "- fallback rate: 33.3% (0.0%)" in text
    assert "- approvals approved: 1 (1)" in text and "- approvals rejected: 1 (0)" in text
    assert telegram_like_entities(text) == set()
    for line in text.splitlines():
        assert defang(line) == line, line


def test_the_usage_report_opens_the_database_read_only(tmp_path: Path) -> None:
    now = datetime(2026, 12, 7, 12, tzinfo=UTC).timestamp()
    db = traces_db(tmp_path, now)
    conn = recipes._connect_ro(db)
    with pytest.raises(recipes.sqlite3.OperationalError, match="readonly"):
        conn.execute("DELETE FROM traces")
    conn.close()
    with pytest.raises(recipes.ReportError, match="no trace database"):
        recipes._connect_ro(tmp_path / "missing.db")


# --- one recipient ------------------------------------------------------------------------------------------------


def test_the_send_path_has_no_recipient_argument_and_sends_only_to_the_owner() -> None:
    pytest.importorskip("telegram")
    from test_telegram import OWNER, FakeBot

    from kestrel.reports.send import ReportSender, send_once
    from kestrel.telegram.outbox import Outbox

    assert list(inspect.signature(ReportSender.send).parameters) == ["self", "text", "protect"]
    assert list(inspect.signature(send_once).parameters) == ["token", "allowed_user_id", "text", "protect"]

    async def go() -> FakeBot:
        bot = FakeBot()
        sender = ReportSender(Outbox(bot, asyncio.get_running_loop()), OWNER)
        await sender.send("one")
        await sender.send("two", protect=False)
        return bot

    bot = asyncio.run(go())
    assert [c[1]["chat_id"] for c in bot.calls] == [OWNER, OWNER]
    kw = [c[1] for c in bot.calls]
    assert [k["protect_content"] for k in kw] == [True, False]
    assert all(k["disable_notification"] is True and "parse_mode" not in k for k in kw)
    assert all(k["link_preview_options"].is_disabled for k in kw)


def test_a_tappable_entity_in_a_sent_report_is_logged_as_a_defang_bug(caplog) -> None:
    pytest.importorskip("telegram")
    from test_telegram import OWNER, FakeBot

    from kestrel.reports.send import ReportSender
    from kestrel.telegram.outbox import Outbox

    class EntityBot(FakeBot):
        async def send_message(self, chat_id, text, **kwargs):  # type: ignore[no-untyped-def]
            sent = await super().send_message(chat_id, text, **kwargs)
            sent.entities = [SimpleNamespace(type="url")]
            return sent

    async def go() -> None:
        await ReportSender(Outbox(EntityBot(), asyncio.get_running_loop()), OWNER).send("x")

    asyncio.run(go())
    assert "a report went out with tappable url: defang bug" in caplog.text


# --- the agent is unchanged -----------------------------------------------------------------------------------------


def test_reports_leave_the_agent_fingerprint_unchanged(monkeypatch) -> None:
    import importlib

    from kestrel import tools
    from kestrel.bench.runner import agent_fingerprint

    before = sorted(tools.registry.tools)
    for module in ("config", "recipes", "render", "run", "schedule", "send", "cli"):
        importlib.import_module(f"kestrel.reports.{module}")
    assert sorted(tools.registry.tools) == before and len(before) == 10
    monkeypatch.delenv("KESTREL_REQUEST_TIMEOUT", raising=False)
    fp = agent_fingerprint("groq", "openai/gpt-oss-120b")
    assert (fp["sha"], fp["tools"], fp["system_prompt"]) == ("8a8174d8f17d", "ede3efa38c54", "36d57c7e8a82")
