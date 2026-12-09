"""The calendar and email watchers share one read-only server process (stage 3): who closes it, what one watcher's
crash does to the other, and what a restart repeats. Offline, with fakes."""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from fake_gcal import FakeCalendar, timed

from kestrel.notify import mail, split
from kestrel.notify.email_watch import CHECK_FLAG
from kestrel.notify.google_source import TOOL
from kestrel.notify.settings import NotifySettings

pytest.importorskip("telegram")

from kestrel.telegram import reminders as reminders_module
from kestrel.telegram.reminders import Reminders

ZONE = "America/New_York"
CHAT = 4242
START = datetime(2026, 11, 21, 14, 0, tzinfo=UTC)  # 09:00 in New York


def vip_mail(subject: str) -> str:
    return "\r\n".join(
        [
            "Received: from mail.x (mail.x. [192.0.2.1]) by mx.google.com with ESMTPS id x1",
            "Authentication-Results: mx.google.com; dmarc=pass header.from=example.org",
            "From: Dana Lee <dana@example.org>",
            "To: owner@example.com",
            f"Subject: {subject}",
            "Date: Sat, 21 Nov 2026 08:59:00 -0500",
            "Content-Type: text/plain; charset=utf-8",
            "",
            "Body.",
            "",
        ]
    )


class SharedSource:
    """One fake server for both watchers: get_events from a fake calendar, the Gmail tools from a fake mailbox."""

    def __init__(self, calendar: FakeCalendar, mailbox: split.FakeMailbox):
        self.calendar, self.mailbox = calendar, mailbox
        self.started = self.closed = 0

    def check(self) -> str:
        return "ok"

    def start(self) -> None:
        self.started += 1

    def call(self, tool, args):
        return self.calendar.call(tool, args) if tool == TOOL else self.mailbox.call(tool, args)

    def close(self) -> None:
        self.closed += 1


class Outbox:
    def __init__(self):
        self.sent: list[str] = []

    async def send(self, chat_id, text, **kwargs):
        self.sent.append(text)
        return SimpleNamespace(message_id=len(self.sent), entities=[])


def settings(tmp_path) -> NotifySettings:
    return NotifySettings(
        enabled=True,
        db_path=tmp_path / "notify.db",
        zone=ZONE,
        stages=frozenset({"reminders", "calendar", "email"}),
        calendar_source=SimpleNamespace(),  # replaced by the fake below
        vips=frozenset({"dana@example.org"}),
        triage="off",
    )


def world(tmp_path, monkeypatch, clock, calendar, mailbox):
    source = SharedSource(calendar, mailbox)
    monkeypatch.setattr(reminders_module, "CalendarSource", lambda _settings: source)
    r = Reminders(settings(tmp_path), CHAT, clock)
    r.store.set_flag(CHECK_FLAG, "test")
    outbox = Outbox()
    return r, source, outbox


async def until(condition, timeout=10.0):
    end = asyncio.get_running_loop().time() + timeout
    while not condition():
        if asyncio.get_running_loop().time() > end:
            raise AssertionError("timed out")
        await asyncio.sleep(0.02)


def alerts(outbox, label):
    return [t for t in outbox.sent if t.startswith(label)]


@pytest.mark.parametrize("first", ["email", "calendar"])
def test_borrowers_never_close_and_the_owner_closes_once(tmp_path, monkeypatch, first):
    clock = split.FakeClock(START)
    calendar = FakeCalendar([timed("e1", "Dentist", START + timedelta(minutes=20))])
    mailbox = split.FakeMailbox([("m1", vip_mail("First"), ["INBOX"])])
    r, source, outbox = world(tmp_path, monkeypatch, clock, calendar, mailbox)

    async def run():
        r.start(outbox)  # type: ignore[arg-type]
        await until(lambda: alerts(outbox, "📅") and alerts(outbox, "📨 Email"))
        assert source.started >= 1 and source.closed == 0
        stopping = r.email_task if first == "email" else r.calendar_task
        assert stopping is not None
        stopping.cancel()
        with pytest.raises(asyncio.CancelledError):
            await stopping
        assert source.closed == 0  # the stopped watcher borrowed it: not closed
        clock.at = START + timedelta(minutes=10)
        if first == "email":  # the calendar watcher keeps delivering
            calendar.items.append(timed("e2", "Haircut", START + timedelta(minutes=35)))
            r.calendar.next_read = None  # type: ignore[union-attr]
            await r.calendar.tick()  # type: ignore[union-attr]
            assert len(alerts(outbox, "📅")) == 2
        else:  # the email watcher keeps delivering
            mailbox.inbox.insert(0, ("m2", vip_mail("Second"), ["INBOX"]))
            r.email.next_poll = None  # type: ignore[union-attr]
            await r.email.tick()  # type: ignore[union-attr]
            assert len(alerts(outbox, "📨 Email")) == 2
        assert source.closed == 0
        r.stop()
        assert source.closed == 1  # once, by its owner
        await asyncio.sleep(0.05)  # the cancelled tasks' cleanup runs: still once
        assert source.closed == 1

    asyncio.run(run())


def test_an_email_crash_never_stops_calendar_alerts_and_is_logged_once(tmp_path, monkeypatch, caplog):
    clock = split.FakeClock(START)
    calendar = FakeCalendar([timed(f"e{i}", f"Meeting {i}", START + timedelta(minutes=10 + 20 * i)) for i in range(3)])
    mailbox = split.FakeMailbox([("bad", vip_mail("Crashes the rules"), ["INBOX"])])
    r, source, outbox = world(tmp_path, monkeypatch, clock, calendar, mailbox)
    cal_watcher = r.calendar_watcher(source, owns_source=False)
    email_watcher = r.email_watcher(source, triage=None, owns_source=False)

    def boom(*_args, **_kwargs):
        raise ValueError("a bug in the rules")

    async def run():
        r._outbox = outbox  # type: ignore[assignment]
        assert await cal_watcher.startup() and await email_watcher.startup()
        monkeypatch.setattr(mail, "decide", boom)  # a bad email: the rules raise on it
        caplog.set_level(logging.WARNING, logger="kestrel.telegram")
        await email_watcher.safe_tick()
        assert r.store.email("gmail:bad").note == "couldn't be read safely"  # recorded once, never retried
        monkeypatch.setattr(email_watcher, "deliver", boom)  # now every email tick crashes
        for minute in range(60):
            clock.at = START + timedelta(minutes=minute)
            await email_watcher.safe_tick()
            await cal_watcher.tick()
        return outbox

    asyncio.run(run())
    assert len(alerts(outbox, "📅")) == 3  # every calendar alert still arrived
    crashes = [rec for rec in caplog.records if "email tick failed" in rec.getMessage()]
    handled = [rec for rec in caplog.records if "couldn't be handled" in rec.getMessage()]
    assert len(crashes) == 1 and len(handled) == 1
    assert source.closed == 0


def test_after_a_restart_nothing_is_delivered_twice(tmp_path, monkeypatch):
    clock = split.FakeClock(START)
    calendar = FakeCalendar([timed("e1", "Dentist", START + timedelta(minutes=20))])
    mailbox = split.FakeMailbox([("m1", vip_mail("Once"), ["INBOX"])])

    async def run_once():
        r, source, outbox = world(tmp_path, monkeypatch, clock, calendar, mailbox)
        r.start(outbox)  # type: ignore[arg-type]
        await until(lambda: alerts(outbox, "📅") and alerts(outbox, "📨 Email"))
        await asyncio.sleep(0.2)
        r.stop()
        await asyncio.sleep(0.05)
        return outbox, source

    first, source1 = asyncio.run(run_once())
    clock.at = START + timedelta(minutes=4)  # the same event and email are still there

    async def run_again():
        r, source, outbox = world(tmp_path, monkeypatch, clock, calendar, mailbox)
        r.start(outbox)  # type: ignore[arg-type]
        await until(lambda: r.calendar is not None and r.calendar.events is not None)  # it has read the calendar
        await until(lambda: r.email is not None and r.email.next_poll is not None)  # and polled the inbox
        await asyncio.sleep(0.3)
        r.stop()
        return outbox, source

    second, source2 = asyncio.run(run_again())
    assert len(alerts(first, "📅")) == 1 and len(alerts(first, "📨 Email")) == 1
    assert second.sent == []  # both watchers came back; the dedupe keys held
    assert source1.closed == 1 and source2.closed == 1
