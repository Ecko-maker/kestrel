"""Scheduled reports (owner decision 2026-12-01, question 2): only inside `kestrel telegram` with KESTREL_NOTIFY=on,
on the notifier's tick, never a second process (Telegram allows one long-polling reader per token).

Reminders' delivery protocol, in the same logs/notify.db: one dedupe key per report and due time
(`report:<name>:<due UTC>`), so two ticks can't send it twice; a failed send is retried on later ticks, at most 3
attempts in all. A due time up to `late_grace` old is sent, labelled "Late"; an older one gets one "missed while Kestrel
was off" line instead (the report isn't built: its numbers would be for a later day than asked). Due times before a
report was first seen are skipped, so adding a report doesn't send a "missed" for last week.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from kestrel.notify.clock import Clock
from kestrel.notify.defang import defang
from kestrel.notify.notifier import LATE_AFTER, STALE_SENDING, describe
from kestrel.notify.parse import local
from kestrel.notify.store import MAX_ATTEMPTS, Store, iso
from kestrel.reports.config import DAYS, Report, When
from kestrel.reports.recipes import ReportError

log = logging.getLogger("kestrel.telegram")

Make = Callable[[Report, date], str]  # builds the message (in a worker thread); raises ReportError
Send = Callable[[str, bool], Awaitable[int | None]]  # (text, protect) -> message id
KINDS = ("report", "report-missed")


def latest_due(when: When, now: datetime, zone: ZoneInfo) -> datetime:
    """The most recent due time at or before `now`, in UTC."""
    here = now.astimezone(zone)
    back = 0 if when.day == "daily" else (here.weekday() - DAYS.index(when.day)) % 7
    step = timedelta(days=1 if when.day == "daily" else 7)
    due = datetime.combine(here.date() - timedelta(days=back), time(when.hour, when.minute), tzinfo=zone)
    if due > here:
        due -= step
    return due.astimezone(now.tzinfo)


def missed_text(report: Report, due: datetime, zone: str) -> str:
    name = defang(report.name)
    return f"Missed while Kestrel was off: report {name}, due {local(due, zone)}. Send /report {name} to run it now."


class ReportTicker:
    def __init__(
        self,
        reports: list[Report],
        store: Store,
        make: Make,
        send: Send,
        clock: Clock,
        *,
        zone: str,
        late_grace: timedelta,
    ):
        self.reports = [r for r in reports if r.when is not None]
        self.store = store
        self.make = make
        self.send = send
        self.clock = clock
        self.zone_name = zone
        self.zone = ZoneInfo(zone)
        self.late_grace = late_grace

    def startup(self) -> None:
        """A report send a crash interrupted is not re-sent (unlike a reminder): it is marked given up and logged;
        /report <name> runs it again."""
        for d in self.store.stale_sending(self.clock.now(), STALE_SENDING):
            if d.kind in KINDS and self.store.retake(d.key, self.clock.now()):
                self.store.mark_sent(d.key, None, self.clock.now())
                log.warning("a report send was interrupted (%s); not re-sent. /report runs it again.", d.kind)

    async def tick(self) -> None:
        now = self.clock.now()
        for report in self.reports:
            assert report.when is not None
            since_name = f"report-since:{report.name}"
            since = self.store.last_tick(since_name)
            if since is None:
                self.store.set_last_tick(now, since_name)
                continue
            due = latest_due(report.when, now, self.zone)
            if due <= since:
                continue
            if now - due > self.late_grace:
                key = f"report-missed:{report.name}:{iso(due)}"
                if self.store.begin(key, "report-missed", now):
                    await self._deliver(key, missed_text(report, due, self.zone_name), True)
                continue
            key = f"report:{report.name}:{iso(due)}"
            if not self.store.begin(key, "report", now):
                continue
            try:
                text = await asyncio.to_thread(self.make, report, due.astimezone(self.zone).date())
            except ReportError as e:
                text = f"Report {defang(report.name)} couldn't be built: {defang(str(e))[:300]}"
            if now - due > LATE_AFTER:
                text = f"Late: due {local(due, self.zone_name)} (the laptop was asleep or Kestrel was off)\n{text}"
            await self._deliver(key, text, report.protect)

    async def _deliver(self, key: str, text: str, protect: bool) -> None:
        try:
            message_id = await self.send(text, protect)
        except Exception as e:
            attempts = self.store.mark_failed(key, describe(e), self.clock.now())
            log.warning("couldn't send a report (attempt %d of %d): %s", attempts, MAX_ATTEMPTS, describe(e))
            return
        self.store.mark_sent(key, message_id, self.clock.now())

    async def run(self, every: timedelta) -> None:
        self.startup()
        while True:
            try:
                await self.tick()
            except Exception as e:
                log.warning("report tick failed: %s", describe(e))
            await asyncio.sleep(every.total_seconds())
