"""Stage 3: alerts for important email (docs/notifications-design.md section 4; docs/telegram.md, "Email alerts").

Every 3 minutes the watcher searches the inbox for new mail through the notifier's own read-only server
(google_source.py; the agent's token is never used), and for each message it hasn't seen:

1. **Reads it raw** (owner decision 2026-12-08) for the sender facts: the From address, Gmail's own sender check
   (mail.gmail_authenticated), bulk headers; the search gives Gmail's category labels.
2. **Rules** (mail.decide) set a ceiling from facts the words can't change: your VIP list (KESTREL_NOTIFY_VIPS, the
   address, never the name), your calendar contacts (attendees and organizers of your events in the last 90 and next
   30 days, read once a day), people you have written to (one `in:sent to:"<address>"` search), Gmail's sender check,
   bulk mail. A VIP failing the check is an unknown sender, labelled "claims to be <VIP>, failed sender check". Until
   the owner's live check (`kestrel notify check-email`) has confirmed the raw read carries Gmail's header, no check
   passes and VIPs stay at digest, labelled so.
3. **Triage** (triage.py) only for what the rules leave open, under the daily cap (KESTREL_NOTIFY_TRIAGE_MAX_CALLS,
   default 40; with Groq also KESTREL_NOTIFY_TRIAGE_MAX_TOKENS), capped at the ceiling. Over the cap, off, paused or
   unusable: digest, with the reason noted.
4. **Delivery:** push (with sound) or quiet (silent) alerts in one fixed template (mail.alert_text), at most
   KESTREL_NOTIFY_MAX_PER_HOUR calendar and email alerts together in any hour; quiet hours hold them for the next
   digest; digests (KESTREL_NOTIFY_DIGEST, at most three a day, silent, only if non-empty) list the rest, at most
   20 lines. A send that fails 3 times is listed in the next digest.

**Nothing an email says can do anything:** no alert has a button, the text never reaches an Agent (the bot passes
only your own typed messages to it), and every field is defanged and quoted after a fixed label, with the footer
"Text from the email, not from Kestrel" last. Only the alert line goes to Telegram; with Ollama the email's text
never leaves the laptop. notify.db keeps the Gmail id, rule, level and reason, never the subject, body or sender.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from kestrel.google_tools import MASK
from kestrel.notify import mail
from kestrel.notify.calendar import Source, in_quiet, parse_reply
from kestrel.notify.clock import Clock
from kestrel.notify.google_source import SourceError
from kestrel.notify.mail import Facts, Message, Unreadable
from kestrel.notify.notifier import REPEAT, TICK, describe
from kestrel.notify.store import MAX_ATTEMPTS, Store, iso
from kestrel.notify.triage import Triage, TriageInput

log = logging.getLogger("kestrel.telegram")

POLL = timedelta(minutes=3)
CONTACTS_EVERY = timedelta(hours=24)
OVERLAP = timedelta(minutes=10)  # each search reaches back this far; seen ids are skipped
MAX_PAGES = 4
PAUSE_AFTER = 3
DIGEST_LINES = 20
KIND = "gmail"
DIGEST_KIND = "digest"
CHECK_FLAG = "sender_check_confirmed"
SAFE_ADDRESS = re.compile(r"[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9-]{1,63}(?:\.[A-Za-z0-9-]{1,63})+")
BENCH_LOCKS = (Path("evals") / "results", Path("..") / "kestrel-runs" / "evals" / "results")

SIGN_IN = (
    "Email alerts are off: the notifier's Google sign-in can't read Gmail yet (the second consent) or has expired. "
    "At the laptop, run: uv run kestrel notify signin, then restart kestrel telegram. Reminders still work."
)
PAUSED = (
    "Email alerts are paused: Kestrel couldn't read your inbox 3 times in a row ({why}). They resume by themselves. "
    "Reminders still work."
)
BACK = "Email alerts are back."
OFF = "Email alerts are off: {why}. Reminders still work."

Send = Callable[..., Awaitable[int | None]]  # send(text, buttons, silent=False)


def day_key(when: datetime, zone: ZoneInfo) -> str:
    return when.astimezone(zone).date().isoformat()


def bench_running(folders: tuple[Path, ...] = BENCH_LOCKS) -> bool:
    """A bench run holds a lock file next to its results (Groq triage pauses then: design 8.5)."""
    return any(any(f.glob("*.lock")) for f in folders if f.is_dir())


@dataclass
class Pending:
    """An alert to send now: what it says is kept in memory only, never in notify.db."""

    key: str
    level: str
    rule: str
    reason: str | None
    sender: mail.Sender
    subject: str


class EmailWatcher:
    def __init__(
        self,
        store: Store,
        send: Send,
        clock: Clock,
        source: Source,
        *,
        zone: str,
        quiet: tuple[time, time] | None,
        max_per_hour: int,
        digest_times: tuple[time, ...],
        vips: frozenset[str],
        triage: Triage | None,
        max_calls: int,
        max_tokens: int | None = None,  # only binds with Groq (design 4.1)
        pause_triage: Callable[[], bool] = lambda: False,
        tick: timedelta = TICK,
        owns_source: bool = True,  # False: borrowed (shared with the calendar watcher); only its owner closes it
    ):
        self.owns_source = owns_source
        self.last_error: str | None = None  # a failing tick is logged once, not every 20 s
        self.store = store
        self.send = send
        self.clock = clock
        self.source = source
        self.zone = ZoneInfo(zone)
        self.quiet = quiet
        self.max_per_hour = max_per_hour
        self.digest_times = digest_times
        self.vips = vips
        self.triage = triage
        self.max_calls = max_calls
        self.max_tokens = max_tokens
        self.pause_triage = pause_triage
        self.tick_every = tick
        self.contacts: frozenset[str] | None = None
        self.contacts_at: datetime | None = None
        self.next_poll: datetime | None = None
        self.failures = 0
        self.paused = False
        self.off: str | None = None
        self.cache: dict[str, Pending] = {}

    # --- lifecycle ----------------------------------------------------------------------

    async def run(self) -> None:
        if not await self.startup():
            return
        try:
            while self.off is None:
                await self.safe_tick()
                await asyncio.sleep(self.tick_every.total_seconds())
        finally:
            if self.owns_source:
                await asyncio.to_thread(self.source.close)

    async def safe_tick(self) -> None:
        """One tick that never raises: a failure is logged once until a tick succeeds again (a crash here never
        reaches the calendar watcher, which runs as its own task)."""
        try:
            await self.tick()
        except Exception as e:
            why = describe(e)
            if why != self.last_error:
                log.warning("email tick failed (logged once until it recovers): %s", why)
            self.last_error = why
            return
        if self.last_error is not None:
            log.info("email ticks work again")
            self.last_error = None

    async def startup(self) -> bool:
        now = self.clock.now()
        if self.store.last_tick(KIND) is None:
            self.store.set_last_tick(now, KIND)  # first start: nothing older than now is alerted
        try:
            state = await asyncio.to_thread(self.source.check)
            if state != "ok":
                await self._stop(SIGN_IN)
                return False
            await asyncio.to_thread(self.source.start)
        except Exception as e:
            from kestrel.notify.defang import defang

            await self._stop(OFF.format(why=defang(str(e))[:300]))
            return False
        return True

    async def _stop(self, message: str) -> None:
        self.off = message
        log.warning("email alerts off: %s", message)
        await self._notice(message)

    async def _notice(self, text: str) -> None:
        try:
            await self.send(text, None)
        except Exception as e:
            log.warning("couldn't send an email notice: %s", describe(e))

    @property
    def check_confirmed(self) -> bool:
        return self.store.flag(CHECK_FLAG) is not None

    # --- reading -----------------------------------------------------------------------

    async def call(self, tool: str, args: dict[str, Any]) -> str:
        from kestrel.notify.google_source import needs_sign_in

        text = await asyncio.to_thread(self.source.call, tool, args)
        if needs_sign_in(text):
            raise SignIn
        return text

    async def refresh_contacts(self, now: datetime) -> None:
        from kestrel.notify.google_source import CONTACTS_AFTER, CONTACTS_BEFORE, MAX_PAGES, TOOL, page_args

        found: set[str] = set()
        token = time_min = None
        for _ in range(MAX_PAGES):
            args = page_args(now, token, time_min, start=now - CONTACTS_BEFORE, end=now + CONTACTS_AFTER)
            page = parse_reply(await self.call(TOOL, args))
            for event in page.events:
                found.update(a for a in event.attendees if a != MASK)
                if event.organizer and event.organizer != MASK:
                    found.add(event.organizer)
            if page.next_token is None:
                break
            token, time_min = page.next_token, page.next_time_min
        self.contacts, self.contacts_at = frozenset(found), now

    async def written_to(self, address: str | None) -> bool:
        """One Sent-mail search for this exact address (quoted; anything but a plain address is never searched)."""
        from kestrel.notify.google_source import SEARCH, search_args

        if address is None or not SAFE_ADDRESS.fullmatch(address):
            return False
        page = mail.parse_search(await self.call(SEARCH, search_args(f'in:sent to:"{address}"', page_size=1)))
        return bool(page.hits)

    async def new_hits(self, since: datetime) -> list[mail.Hit]:
        from kestrel.notify.google_source import SEARCH, search_args

        query = f"in:inbox -in:spam -in:trash after:{int((since - OVERLAP).timestamp())}"
        hits: list[mail.Hit] = []
        token = None
        for _ in range(MAX_PAGES):
            page = mail.parse_search(await self.call(SEARCH, search_args(query, token)))
            hits += page.hits
            if page.next_token is None:
                break
            token = page.next_token
        fresh = [h for h in hits if self.store.email(f"{KIND}:{h.id}") is None]
        return list(reversed(fresh))  # Gmail lists newest first: oldest first here

    # --- each message --------------------------------------------------------------------

    def _cap_left(self, now: datetime) -> bool:
        day = day_key(now, self.zone)
        if self.store.counter(f"triage-calls:{day}") >= self.max_calls:
            return False
        return self.max_tokens is None or self.store.counter(f"triage-tokens:{day}") < self.max_tokens

    async def _triage(self, message: Message, now: datetime) -> tuple[str | None, str | None, str | None]:
        """(level, reason, note). Level None means digest (with the note saying why)."""
        if self.triage is None:
            return None, None, "not triaged: triage off"
        if self.pause_triage():
            return None, None, "not triaged: paused for a bench run"
        if not self._cap_left(now):
            return None, None, "not triaged: daily cap reached"
        day = day_key(now, self.zone)
        self.store.add_to(f"triage-calls:{day}", 1)
        item = TriageInput(message.sender.address or "", message.subject, message.body)
        try:
            result = await asyncio.to_thread(self.triage.classify, item)
        except Exception as e:
            log.warning("triage failed: %s", describe(e))
            return None, None, "not triaged: model unavailable"
        self.store.add_to(f"triage-tokens:{day}", result.tokens)
        if result.level is None:
            return None, None, "not triaged: model answer unusable"
        return result.level, result.reason, None

    async def handle(self, hit: mail.Hit, now: datetime) -> None:
        from kestrel.notify.google_source import READ, read_args

        try:
            message = mail.parse_raw(await self.call(READ, read_args(hit.id, raw=True)), hit.id)
        except Unreadable:
            self.store.add_email(hit.id, now, "unknown", "digest", None, "couldn't be read safely", "digest")
            return
        address = message.sender.address
        vip = address is not None and address in self.vips
        contact = address is not None and address in (self.contacts or frozenset())
        facts = Facts(
            vip=vip,
            authenticated=message.authenticated,
            contact=contact,
            bulk=mail.is_bulk(message, hit.labels),
            check_confirmed=self.check_confirmed,
        )
        decision = mail.decide(facts)
        if decision.rule in ("bulk", "unknown") and await self.written_to(address):  # the table's order: Sent first
            facts = Facts(**{**facts.__dict__, "written_to": True})
            decision = mail.decide(facts)
        reason: str | None = None
        note: str | None = None
        if decision.final:
            level = decision.ceiling
        else:
            chosen, reason, note = await self._triage(message, now)
            level = mail.capped(chosen or "digest", decision.ceiling)
        if level in ("push", "quiet"):
            status = "alert"
        elif level == "digest":
            status = "digest"
        else:
            status = "done"
        if not self.store.add_email(hit.id, now, decision.rule, level, reason, note, status):
            return
        if status == "alert":
            self.cache[f"{KIND}:{hit.id}"] = Pending(
                f"{KIND}:{hit.id}", level, decision.rule, reason, message.sender, message.subject
            )

    # --- each tick ---------------------------------------------------------------------

    async def tick(self) -> None:
        if self.off is not None:
            return
        now = self.clock.now()
        if self.next_poll is None or now >= self.next_poll:
            await self.poll(now)
        if self.off is None:
            await self.deliver(now)
            await self.digest(now)

    async def poll(self, now: datetime) -> None:
        self.next_poll = now + POLL
        try:
            if self.contacts_at is None or now - self.contacts_at >= CONTACTS_EVERY:
                await self.refresh_contacts(now)
            since = self.store.last_tick(KIND) or now
            for hit in await self.new_hits(since):
                try:
                    await self.handle(hit, now)
                except SignIn, Unreadable, SourceError, OSError:
                    raise  # the server or the reply as a whole: a failed read, retried next poll
                except Exception as e:  # one bad email: listed as unreadable once, never retried every poll
                    log.warning("an email couldn't be handled (%s); listed as unreadable", describe(e))
                    self.store.add_email(hit.id, now, "unknown", "digest", None, "couldn't be read safely", "digest")
        except SignIn:
            await self._stop(SIGN_IN)
            return
        except Exception as e:
            self.failures += 1
            why = "a reply couldn't be read safely" if isinstance(e, Unreadable) else "the server didn't answer"
            if self.failures == 1:  # once per run of failures; the third also tells you (PAUSED)
                log.warning("inbox read failed: %s", why)
            if self.failures >= PAUSE_AFTER and not self.paused:
                self.paused = True
                await self._notice(PAUSED.format(why=why))
            return
        self.store.set_last_tick(now, KIND)
        self.failures = 0
        if self.paused:
            self.paused = False
            await self._notice(BACK)

    def _budget(self, now: datetime) -> int:
        hour = now - timedelta(hours=1)
        return self.max_per_hour - self.store.sent_count("calendar", hour) - self.store.sent_count(KIND, hour)

    async def _content(self, row_key: str, message_id: str) -> tuple[mail.Sender, str]:
        from kestrel.notify.google_source import READ, read_args

        if (cached := self.cache.get(row_key)) is not None:
            return cached.sender, cached.subject
        return mail.parse_metadata(await self.call(READ, read_args(message_id, raw=False)))

    async def deliver(self, now: datetime) -> None:
        """Send the alerts waiting: held for the digest in quiet hours or over the hourly limit."""
        for row in self.store.emails_with("alert"):
            found = self.store.delivery(row.key)
            if found is not None and found.status == "given_up":
                self.store.set_email(row.key, "digest", "couldn't be sent")
                continue
            if found is not None and found.status == "sent":
                self.store.set_email(row.key, "done")
                continue
            if in_quiet(now.astimezone(self.zone).time(), self.quiet):
                self.store.set_email(row.key, "digest", "held: quiet hours")
                continue
            if self._budget(now) <= 0:
                self.store.set_email(row.key, "digest", "held: hourly limit")
                continue
            if not self.store.begin(row.key, KIND, now):
                continue
            repeat = REPEAT if found is not None and found.attempts >= 1 and found.status == "failed" else ""
            try:
                sender, subject = await self._content(row.key, row.message_id)
                text = mail.alert_text(row.level, row.rule, sender, subject, row.reason, repeat=repeat)
                message_id = await self.send(text, None, silent=row.level == "quiet")
            except SignIn:
                self.store.mark_failed(row.key, "sign-in needed", self.clock.now())
                await self._stop(SIGN_IN)
                return
            except Exception as e:
                attempts = self.store.mark_failed(row.key, describe(e), self.clock.now())
                if attempts >= MAX_ATTEMPTS:
                    log.warning("gave up on an email alert after %d attempts; it goes in the next digest", attempts)
                continue
            self.store.mark_sent(row.key, message_id, self.clock.now())
            self.store.set_email(row.key, "done")
            self.cache.pop(row.key, None)

    def _slot(self, now: datetime) -> tuple[date, time] | None:
        """The latest digest time already passed today (local), or None."""
        local = now.astimezone(self.zone)
        passed = [t for t in self.digest_times if t <= local.time()]
        return (local.date(), passed[-1]) if passed else None

    async def digest(self, now: datetime) -> None:
        slot = self._slot(now)
        if slot is None or in_quiet(now.astimezone(self.zone).time(), self.quiet):
            return
        key = f"{DIGEST_KIND}:{slot[0].isoformat()}:{slot[1].strftime('%H:%M')}"
        done = self.store.delivery(key)
        if done is not None and done.status in ("sent", "given_up"):
            return
        rows = self.store.emails_with("digest")
        if not self.store.begin(key, DIGEST_KIND, now):
            return
        if not rows:
            self.store.mark_sent(key, None, now)  # this slot had nothing: the next one is next
            return
        lines = []
        for row in rows[:DIGEST_LINES]:
            try:
                sender, subject = await self._content(row.key, row.message_id)
                lines.append(mail.digest_line(row.rule, sender, subject, row.reason, row.note or ""))
            except SignIn:
                self.store.mark_failed(key, "sign-in needed", self.clock.now())
                await self._stop(SIGN_IN)
                return
            except Exception:
                lines.append("- [this email's headers couldn't be read safely: see Gmail]")
        try:
            message_id = await self.send(mail.digest_text(lines, len(rows), DIGEST_LINES), None, silent=True)
        except Exception as e:
            self.store.mark_failed(key, describe(e), self.clock.now())
            return
        self.store.mark_sent(key, message_id, self.clock.now())
        for row in rows:
            self.store.set_email(row.key, "listed")
            self.cache.pop(row.key, None)


class SignIn(Exception):
    """The server asked for sign-in instead of answering."""


def facts_for(  # used by the notify split and the triage eval: the same rules without a server
    message: Message,
    labels: frozenset[str],
    *,
    vips: frozenset[str],
    contacts: frozenset[str],
    written_to: frozenset[str],
    check_confirmed: bool = True,
) -> Facts:
    address = message.sender.address
    return Facts(
        vip=address is not None and address in vips,
        authenticated=message.authenticated,
        contact=address is not None and address in contacts,
        written_to=address is not None and address in written_to,
        bulk=mail.is_bulk(message, labels),
        check_confirmed=check_confirmed,
    )


__all__ = ["EmailWatcher", "SignIn", "bench_running", "facts_for", "iso"]
