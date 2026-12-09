"""Reminders in the Telegram channel (docs/notifications-design.md, section 2): `/remind`, `/reminders`,
`/cancel <n>`, and the Done / Snooze buttons. Only with KESTREL_NOTIFY=on.

All of it runs in the bot, before any Agent: no model reads these commands and none of it is a tool,
so the agent fingerprint is unchanged. Only `/remind` creates a reminder (owner decision 2026-11-13):
plain text such as "remind me what we discussed" goes to the Agent unchanged, as with notify off. A
reminder's text is always the owner's own typed words (the bot already refuses forwarded messages
and never passes quoted text), and it is defanged wherever it is shown, so nothing in it is tappable.

Button presses are checked like card presses: the allowed user (checked by the bot), a private chat
that is the user's, a known reminder of that chat, and the message that carries its buttons now.

With KESTREL_NOTIFY_STAGES=calendar, the calendar watcher (kestrel.notify.calendar) runs next to the
reminder ticker and sends through the same `send`: plain text, no buttons, to the owner's chat only, never
into an Agent. With `email` too, the email watcher (kestrel.notify.email_watch) does the same, sharing the
calendar watcher's read-only server process; its `quiet` alerts and digests are sent silently.
"""

import asyncio
import contextlib
import logging
from zoneinfo import ZoneInfo

from telegram import InlineKeyboardButton, InlineKeyboardMarkup

from kestrel.notify.calendar import CalendarWatcher, Source
from kestrel.notify.clock import Clock
from kestrel.notify.defang import defang, tappable_entities
from kestrel.notify.email_watch import EmailWatcher, bench_running
from kestrel.notify.google_source import CalendarSource
from kestrel.notify.notifier import AWAKE, Buttons, Notifier, reminder_text, snooze_until
from kestrel.notify.parse import HELP, ParseError, local, parse_reminder
from kestrel.notify.settings import NotifySettings
from kestrel.notify.store import Store, TooMany
from kestrel.telegram.outbox import Outbox, describe

log = logging.getLogger("kestrel.telegram")

COMMANDS = ("/remind", "/reminders", "/cancel")


def markup(keyboard: Buttons | None) -> InlineKeyboardMarkup | None:
    if not keyboard:
        return None
    return InlineKeyboardMarkup([[InlineKeyboardButton(label, callback_data=data) for label, data in keyboard]])


class Reminders:
    def __init__(self, settings: NotifySettings, chat_id: int, clock: Clock):
        self.settings = settings
        self.zone = ZoneInfo(settings.zone)
        self.chat_id = chat_id  # the allowed user's private chat: reminders go only there
        self.clock = clock
        self.store = Store(settings.db_path)
        self.notifier: Notifier | None = None
        self.task: asyncio.Task | None = None
        self.calendar: CalendarWatcher | None = None
        self.calendar_task: asyncio.Task | None = None
        self.email: EmailWatcher | None = None
        self.email_task: asyncio.Task | None = None
        self.source: CalendarSource | None = None  # created and owned here; the watchers only borrow it
        self._outbox: Outbox | None = None

    # --- lifecycle ------------------------------------------------------------------------

    def start(self, outbox: Outbox) -> None:
        self._outbox = outbox
        self.notifier = Notifier(self.store, self.send, self.clock, late_grace=self.settings.late_grace)
        self.task = asyncio.create_task(self.notifier.run())
        if self.settings.calendar_source is not None and (self.settings.calendar or self.settings.email):
            self.source = CalendarSource(self.settings.calendar_source)  # one server process for both watchers
        if self.settings.calendar and self.source is not None:
            self.calendar = self.calendar_watcher(self.source, owns_source=False)
            self.calendar_task = asyncio.create_task(self.calendar.run())
        if self.settings.email and self.source is not None:
            self.email = self.email_watcher(self.source, owns_source=False)
            self.email_task = asyncio.create_task(self.email.run())

    def email_watcher(self, source: Source, triage: object = None, *, owns_source: bool = True) -> EmailWatcher:
        s = self.settings
        if triage is None and s.triage != "off":
            from kestrel.notify.triage import LLMTriage

            try:
                triage = LLMTriage(s.triage, s.triage_model)
            except Exception as e:  # e.g. Groq chosen without a key: rules only, and you're told in the log
                log.warning("email triage unavailable (%s): rules only", describe(e))
                triage = None
        return EmailWatcher(
            self.store,
            self.send,
            self.clock,
            source,
            zone=s.zone,
            quiet=s.quiet,
            max_per_hour=s.max_per_hour,
            digest_times=s.digest,
            vips=s.vips,
            triage=triage,  # type: ignore[arg-type]
            max_calls=s.triage_max_calls,
            max_tokens=s.triage_max_tokens if s.triage == "groq" else None,
            pause_triage=bench_running if s.triage == "groq" else (lambda: False),
            owns_source=owns_source,
        )

    def calendar_watcher(self, source: Source, *, owns_source: bool = True) -> CalendarWatcher:
        s = self.settings
        return CalendarWatcher(
            self.store,
            self.send,
            self.clock,
            source,
            zone=s.zone,
            lead=s.cal_lead,
            quiet=s.quiet,
            summary_at=s.cal_summary,
            max_per_hour=s.max_per_hour,
            trusted=s.trusted_organizers,
            owns_source=owns_source,
        )

    def stop(self) -> None:
        for task in (self.task, self.calendar_task, self.email_task):
            if task is not None:
                task.cancel()
        for watcher in (self.calendar, self.email):  # a watcher made with its own source (tests) still closes it
            if watcher is not None and watcher.owns_source:
                watcher.source.close()
        if self.source is not None:  # the shared one: closed once, by its owner
            self.source.close()
            self.source = None
        self.store.close()

    @property
    def outbox(self) -> Outbox:
        if self._outbox is None:
            raise RuntimeError("reminders aren't started yet")
        return self._outbox

    async def send(self, text: str, keyboard: Buttons | None, silent: bool = False) -> int | None:
        """The notifier's send: one plain-text message to the owner (silent: no sound). Errors go back to the
        notifier. Design 5.2's runtime check: if Telegram found anything tappable in it, the template has a bug."""
        extra = {"disable_notification": True} if silent else {}
        sent = await self.outbox.send(self.chat_id, text, reply_markup=markup(keyboard), **extra)
        if found := tappable_entities(sent):
            log.warning("a reminder went out with tappable %s: defang bug (design 5.2)", ", ".join(found))
        return getattr(sent, "message_id", None)

    async def say(self, chat_id: int, text: str) -> None:
        try:
            await self.outbox.send(chat_id, text)
        except Exception as e:
            log.warning("couldn't send a message to Telegram: %s", describe(e))

    # --- messages ---------------------------------------------------------------------------

    async def handle(self, chat_id: int, text: str) -> bool:
        """True if the message was one of the reminder commands (and was answered). Anything else,
        "remind me ..." included, is left to the bot as before."""
        if not text.startswith("/"):
            return False
        name, _, rest = text.partition(" ")
        name = name.split("@")[0].lower()
        if name not in COMMANDS:
            return False
        if name == "/remind":
            await (self.remind(chat_id, rest) if rest.strip() else self.say(chat_id, HELP))
        elif name == "/reminders":
            await self.say(chat_id, self.listing(chat_id))
        else:
            await self.cancel(chat_id, rest)
        return True

    async def remind(self, chat_id: int, body: str) -> None:
        now = self.clock.now()
        try:
            parsed = parse_reminder(body, now, self.zone)
            reminder = self.store.add(chat_id, parsed.text, parsed.due, self.settings.zone, now)
        except (ParseError, TooMany) as e:
            await self.say(chat_id, str(e))
            return
        zone = self.settings.zone
        lines = [f"Reminder #{reminder.id} set: {local(parsed.due, zone)} ({zone}): {defang(parsed.text)}"]
        if parsed.rolled:
            lines.append("That's tomorrow: the time has passed today.")
        if parsed.repeated:
            lines.append("The clocks go back that night, so that time happens twice: this is the first one.")
        lines.append(AWAKE)
        await self.say(chat_id, "\n".join(lines))

    def listing(self, chat_id: int) -> str:
        found = self.store.listing(chat_id)
        if not found:
            return "No pending reminders.\n" + AWAKE
        lines = [f"Pending reminders ({self.settings.zone}):"]
        for r in found:
            note = "  NOT DELIVERED (Telegram refused it 3 times)" if r.status == "undelivered" else ""
            lines.append(f"#{r.id}  {local(r.due, r.zone)}  {defang(r.text)}{note}")
        lines += ["Cancel one with /cancel <number>.", AWAKE]
        return "\n".join(lines)

    async def cancel(self, chat_id: int, rest: str) -> None:
        number = rest.strip().lstrip("#")
        if not number.isascii() or not number.isdigit():
            await self.say(chat_id, "Which one? /reminders lists them; then /cancel <number>.")
            return
        reminder = self.store.get(int(number))
        if (
            reminder is None
            or reminder.chat_id != chat_id
            or not self.store.set_status(reminder.id, "cancelled", only_from=("pending", "undelivered"))
        ):
            await self.say(chat_id, f"No pending reminder #{number}. /reminders lists them.")
            return
        await self.say(chat_id, f"Cancelled #{reminder.id}: {defang(reminder.text)}")

    # --- buttons --------------------------------------------------------------------------

    @staticmethod
    def is_reminder_button(data: str | None) -> bool:
        return data is not None and data.startswith(("rd:", "rs:"))

    async def press(self, chat_id: int, message_id: int | None, data: str) -> bool:
        """Done or Snooze. False (ignored, not answered) unless it is a button on the message that
        carries this reminder's buttons now, in the owner's chat."""
        action, _, number = data.partition(":")
        if chat_id != self.chat_id or not number.isascii() or not number.isdigit():
            return False
        reminder = self.store.get(int(number))
        if (
            reminder is None
            or reminder.chat_id != chat_id
            or reminder.status != "sent"
            or reminder.message_id is None
            or reminder.message_id != message_id
        ):
            return False
        now = self.clock.now()
        if action == "rd":
            if not self.store.set_status(reminder.id, "done", only_from=("sent",)):
                return False
            outcome = "Done."
        else:
            until = snooze_until(now)
            if not self.store.snooze(reminder.id, until):
                return False
            outcome = f"Snoozed until {local(until, reminder.zone)}."
        with contextlib.suppress(Exception):  # the buttons go; a failed edit changes nothing stored
            await self.outbox.call(
                "edit_message_text",
                chat_id=chat_id,
                message_id=message_id,
                text=f"{reminder_text(reminder)}\n\n{outcome}",
            )
        return True
