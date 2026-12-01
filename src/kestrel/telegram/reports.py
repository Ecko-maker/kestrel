"""Reports in the Telegram channel (docs/analytics-reports-design.md, section 6): `/report <name>` runs one report you
configured in reports.toml; `/reports` lists them. With KESTREL_NOTIFY=on, reports with `when` are also sent on
schedule by the notifier's tick (kestrel.reports.schedule).

Like reminders, all of it runs in the bot before any Agent: no model reads these commands and none of it is a tool.
`/report` takes only a configured name: it can't name a dataset, a recipe, a tool or a recipient. Reports go to the
allowed user's private chat only (kestrel.reports.send).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from datetime import date

from kestrel.notify.clock import Clock
from kestrel.notify.defang import defang
from kestrel.notify.notifier import TICK
from kestrel.notify.settings import NotifySettings
from kestrel.notify.store import Store
from kestrel.reports.config import Report, find
from kestrel.reports.recipes import ReportError
from kestrel.reports.schedule import ReportTicker
from kestrel.reports.send import ReportSender
from kestrel.telegram.outbox import Outbox, describe

log = logging.getLogger("kestrel.telegram")

COMMANDS = ("/report", "/reports")
HELP = "/report <name>  run a report from reports.toml; /reports  list them"

Make = Callable[[Report, date], str]


class Reports:
    def __init__(self, reports: list[Report], chat_id: int, clock: Clock, make: Make):
        self.reports = reports
        self.chat_id = chat_id  # the allowed user's private chat: reports go only there
        self.clock = clock
        self.make = make
        self.sender: ReportSender | None = None
        self.ticker: ReportTicker | None = None
        self.task: asyncio.Task | None = None
        self._outbox: Outbox | None = None

    def start(self, outbox: Outbox, *, notify: NotifySettings | None, store: Store | None) -> None:
        self._outbox = outbox
        self.sender = ReportSender(outbox, self.chat_id)
        scheduled = [r for r in self.reports if r.when is not None]
        if scheduled and notify is not None and notify.enabled and store is not None:
            self.ticker = ReportTicker(
                self.reports, store, self.make, self._send, self.clock, zone=notify.zone, late_grace=notify.late_grace
            )
            self.task = asyncio.create_task(self.ticker.run(TICK))

    def stop(self) -> None:
        if self.task is not None:
            self.task.cancel()

    async def _send(self, text: str, protect: bool) -> int | None:
        if self.sender is None:
            raise RuntimeError("reports aren't started yet")
        return await self.sender.send(text, protect=protect)

    async def say(self, text: str) -> None:
        if self._outbox is None:
            return
        try:
            await self._outbox.send(self.chat_id, text)
        except Exception as e:
            log.warning("couldn't send a message to Telegram: %s", describe(e))

    async def handle(self, chat_id: int, text: str) -> bool:
        """True if it was /report or /reports (and was answered). Only in the owner's chat."""
        if not text.startswith("/") or chat_id != self.chat_id:
            return False
        name, _, rest = text.partition(" ")
        name = name.split("@")[0].lower()
        if name not in COMMANDS:
            return False
        if name == "/reports" or not rest.strip():
            await self.say(self.listing())
            return True
        report = find(self.reports, rest.strip().lower())
        if report is None:
            await self.say(f"No report named {defang(rest.strip()[:40])}. {self.listing()}")
            return True
        today = self.clock.now().date()
        try:
            message = await asyncio.to_thread(self.make, report, today)
        except ReportError as e:
            await self.say(f"Report {defang(report.name)} couldn't be built: {defang(str(e))[:300]}")
            return True
        try:
            await self._send(message, report.protect)
        except Exception as e:
            log.warning("couldn't send a report: %s", describe(e))
        return True

    def listing(self) -> str:
        if not self.reports:
            return "No reports configured (reports.toml; docs/reports.md)."
        lines = ["Reports:"]
        for r in self.reports:
            when = f", {r.when}" if r.when is not None else ""
            lines.append(f"- {defang(r.name)} ({r.recipe}{when})")
        lines.append("Run one with /report <name>.")
        return "\n".join(lines)
