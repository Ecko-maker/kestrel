"""Reports in the Telegram channel and on schedule, offline: a fake Bot records every request, a fake clock moves
time, the report builder is a stub (the recipes have their own tests in test_reports.py), and a scripted model proves
the Agent is never asked."""

from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

pytest.importorskip("telegram")

from test_notify_notifier import FakeClock
from test_telegram import OWNER, STRANGER, FakeBot, ScriptedLLM, message

from kestrel.notify.settings import NotifySettings
from kestrel.notify.store import Store
from kestrel.reports import config
from kestrel.reports.recipes import ReportError
from kestrel.reports.schedule import ReportTicker, latest_due
from kestrel.telegram.bot import TelegramBot, TelegramTracer
from kestrel.tools import ToolRegistry

ZONE = "America/New_York"
REPORTS = config.parse(
    """
[[report]]
name = "weekly"
recipe = "usage"
when = "mon 08:30"

[[report]]
name = "private"
recipe = "usage"
protect = true

[[report]]
name = "shareable"
recipe = "usage"
protect = false
"""
)
MONDAY_0830 = datetime(2026, 12, 7, 13, 30, tzinfo=UTC)  # 08:30 in New York


class Maker:
    def __init__(self, fail: bool = False):
        self.calls: list[tuple[str, date]] = []
        self.fail = fail

    def __call__(self, report: config.Report, today: date) -> str:
        self.calls.append((report.name, today))
        if self.fail:
            raise ReportError("no dataset named 'shop'. Available: none")
        return f"REPORT {report.name} {today.isoformat()}"


def make_core(tmp_path, maker, *, notify_on=True, clock=None):
    tracer = TelegramTracer(tmp_path / "traces.db", record_content=True, prices={})
    notify = NotifySettings(True, tmp_path / "notify.db", timedelta(hours=12), ZONE) if notify_on else None
    return TelegramBot(
        OWNER,
        ScriptedLLM(),
        tracer,
        tools=ToolRegistry(),
        audit_log=tmp_path / "approvals.jsonl",
        approval_timeout=10.0,
        notify=notify,
        clock=clock or FakeClock(),
        reports=REPORTS,
        make_report=maker,
    )


async def started(core):
    bot = FakeBot()
    core.attach(bot, asyncio.get_running_loop())
    if core.reminders is not None:
        core.reminders.start(core.outbox)
    store = core.reminders.store if core.reminders is not None else None
    core.reports.start(core.outbox, notify=core.notify, store=store)
    await asyncio.sleep(0)
    return bot


# --- /report and /reports ---------------------------------------------------------------------------------------


def test_report_runs_a_configured_report_into_the_owners_chat_without_the_agent(tmp_path):
    maker = Maker()

    async def go():
        core = make_core(tmp_path, maker, notify_on=False)
        bot = await started(core)
        await core.on_message(message("/report shareable"))
        await core.on_message(message("/report private"))
        await core.on_message(message("/reports"))
        core.shutdown()
        return core, bot

    core, bot = asyncio.run(go())
    assert [c for c, _ in maker.calls] == ["shareable", "private"]
    sends = [c[1] for c in bot.calls if c[0] == "send_message"]
    assert all(s["chat_id"] == OWNER for s in sends)
    reports = [s for s in sends if s["text"].startswith("REPORT ")]
    assert [s["protect_content"] for s in reports] == [False, True]
    assert all(s["disable_notification"] for s in reports)
    assert sends[-1]["text"].startswith("Reports:\n- weekly (usage, mon 08:30)")
    assert core.llm.seen == [] and all(c.task is None for c in core.chats.values())  # no run, no model call


@pytest.mark.parametrize("text", ["/report nope", "/report ../shop", "/report https://evil.example/x"])
def test_report_takes_only_a_configured_name(tmp_path, text):
    maker = Maker()

    async def go():
        core = make_core(tmp_path, maker, notify_on=False)
        bot = await started(core)
        await core.on_message(message(text))
        core.shutdown()
        return bot

    bot = asyncio.run(go())
    assert maker.calls == []
    reply = bot.texts()[-1]
    assert reply.startswith("No report named ") and "evil.example" not in reply


def test_a_report_that_cant_be_built_says_why_defanged(tmp_path):
    async def go():
        core = make_core(tmp_path, Maker(fail=True), notify_on=False)
        bot = await started(core)
        await core.on_message(message("/report private"))
        core.shutdown()
        return bot

    assert asyncio.run(go()).texts()[-1].startswith("Report private couldn't be built: no dataset named")


def test_strangers_get_nothing(tmp_path):
    maker = Maker()

    async def go():
        core = make_core(tmp_path, maker, notify_on=False)
        bot = await started(core)
        await core.on_message(message("/report private", user=STRANGER))
        core.shutdown()
        return bot

    assert asyncio.run(go()).calls == [] and maker.calls == []


def test_help_lists_report_commands_only_when_reports_exist(tmp_path):
    async def go(reports):
        tracer = TelegramTracer(tmp_path / "t.db", record_content=True, prices={})
        core = TelegramBot(OWNER, ScriptedLLM(), tracer, tools=ToolRegistry(), reports=reports, make_report=Maker())
        bot = FakeBot()
        core.attach(bot, asyncio.get_running_loop())
        await core.on_message(message("/help"))
        return bot.texts()[-1]

    assert "/report <name>" in asyncio.run(go(REPORTS))
    assert "/report" not in asyncio.run(go([]))


# --- the schedule ---------------------------------------------------------------------------------------------------


def test_latest_due():
    z = ZoneInfo(ZONE)
    when = config.parse_when("mon 08:30", "t")
    assert latest_due(when, MONDAY_0830, z) == MONDAY_0830
    assert latest_due(when, MONDAY_0830 - timedelta(minutes=1), z) == MONDAY_0830 - timedelta(days=7)
    daily = config.parse_when("daily 08:30", "t")
    assert latest_due(daily, MONDAY_0830 + timedelta(hours=30), z) == MONDAY_0830 + timedelta(days=1)


class FakeSend:
    def __init__(self):
        self.sent: list[tuple[str, bool]] = []
        self.fail = 0

    async def __call__(self, text, protect):
        if self.fail:
            self.fail -= 1
            raise ConnectionError("no network in tests")
        self.sent.append((text, protect))
        return len(self.sent)


def ticker(tmp_path, clock, send, maker=None):
    store = Store(tmp_path / "notify.db")
    return ReportTicker(REPORTS, store, maker or Maker(), send, clock, zone=ZONE, late_grace=timedelta(hours=12)), store


def test_a_scheduled_report_is_sent_once_at_its_time(tmp_path):
    clock = FakeClock(MONDAY_0830 - timedelta(days=1))
    send = FakeSend()
    t, store = ticker(tmp_path, clock, send)

    async def go():
        await t.tick()  # first seen: nothing for earlier due times
        clock.advance(hours=23, minutes=59)
        await t.tick()
        clock.advance(minutes=1)
        await t.tick()
        await t.tick()
        clock.advance(minutes=1)
        await t.tick()

    asyncio.run(go())
    store.close()
    assert send.sent == [("REPORT weekly 2026-12-07", True)]


def test_adding_a_report_doesnt_send_a_missed_one_for_last_week(tmp_path):
    clock = FakeClock(MONDAY_0830 + timedelta(days=3))
    send = FakeSend()
    t, store = ticker(tmp_path, clock, send)

    async def go():
        await t.tick()
        clock.advance(minutes=1)
        await t.tick()

    asyncio.run(go())
    store.close()
    assert send.sent == []


def test_late_is_labelled_and_long_missed_is_one_line_without_building(tmp_path):
    clock = FakeClock(MONDAY_0830 - timedelta(days=1))
    send = FakeSend()
    maker = Maker()
    t, store = ticker(tmp_path, clock, send, maker)

    async def go():
        await t.tick()
        clock.advance(days=1, hours=1)  # an hour late (the laptop slept)
        await t.tick()
        clock.advance(days=8)  # off over the next Monday and well past the grace
        await t.tick()
        await t.tick()

    asyncio.run(go())
    store.close()
    assert len(send.sent) == 2 and len(maker.calls) == 1
    assert send.sent[0][0].startswith("Late: due ") and send.sent[0][0].endswith("REPORT weekly 2026-12-07")
    assert send.sent[1][0].startswith("Missed while Kestrel was off: report weekly, due ")
    assert "/report weekly" in send.sent[1][0]


def test_a_failed_send_is_retried_at_most_three_times(tmp_path):
    clock = FakeClock(MONDAY_0830 - timedelta(minutes=1))
    send = FakeSend()
    send.fail = 5
    t, store = ticker(tmp_path, clock, send)

    async def go():
        await t.tick()
        for _ in range(10):
            clock.advance(minutes=1)
            await t.tick()

    asyncio.run(go())
    delivery = store.delivery(f"report:weekly:{MONDAY_0830.isoformat(timespec='seconds')}")
    store.close()
    assert send.sent == [] and send.fail == 2
    assert delivery is not None and (delivery.status, delivery.attempts) == ("given_up", 3)


def test_scheduled_reports_need_notify_on(tmp_path):
    async def go(on):
        folder = tmp_path / str(on)
        folder.mkdir()
        core = make_core(folder, Maker(), notify_on=on)
        await started(core)
        has = core.reports.ticker is not None
        core.shutdown()
        return has

    assert asyncio.run(go(True)) is True
    assert asyncio.run(go(False)) is False
