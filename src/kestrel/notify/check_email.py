"""`kestrel notify check-email`: the owner's live check of Gmail's sender check, at the laptop (stage 3; owner
decision 2026-12-08). No model, no Groq.

workspace-mcp 2.3.0's header summary never includes `Authentication-Results`, so the email watcher reads each new
message raw and trusts only Gmail's own header in it (kestrel.notify.mail.gmail_header). Whether the pinned server's
raw reply really carries that header for your mail is checked here, once, before any VIP can push:

1. with the notifier's own read-only token (email stage: `kestrel notify signin` first), search the inbox's newest
   messages and read up to 10 of them raw;
2. count how many the parser can read, how many carry Gmail's own header, and how many pass the sender check;
3. if at least CONFIRM_AT carry Gmail's header, write "confirmed" into notify.db. Until then the watcher treats every
   sender check as not passed (VIPs stay at digest, labelled "sender check not set up yet").

It prints only counts: never an address, subject, header or any text from a message.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from kestrel.notify import mail
from kestrel.notify.email_watch import CHECK_FLAG
from kestrel.notify.google_source import (
    READ,
    SEARCH,
    CalendarSource,
    SourceError,
    check_token,
    load_source_settings,
    needs_sign_in,
    read_args,
    search_args,
)
from kestrel.notify.settings import DEFAULT_DB, NotifyConfigError
from kestrel.notify.store import Store, iso

SAMPLE = 10
CONFIRM_AT = 3  # messages carrying Gmail's own header: a few, so one odd message can't decide it either way


def check_email(
    env: os._Environ[str] | dict[str, str] | None = None,
    *,
    print_line: Callable[[str], None] = print,
    source: CalendarSource | None = None,
    db_path: Path | None = None,
) -> int:
    env = os.environ if env is None else env
    try:
        settings = load_source_settings(
            env, project=Path.cwd(), workspace=Path(env.get("KESTREL_WORKSPACE") or "workspace"), email=True
        )
        if check_token(settings.credentials_dir, email=True) != "ok":
            print_line(
                "The notifier's token can't read Gmail yet. First run: uv run kestrel notify signin (with "
                "KESTREL_NOTIFY_STAGES including email)."
            )
            return 2
    except (NotifyConfigError, SourceError) as e:
        print_line(str(e))
        return 2
    source = source or CalendarSource(settings)
    read = with_header = passed = unreadable = 0
    try:
        source.start()
        found = source.call(SEARCH, search_args("in:inbox -in:spam -in:trash", page_size=SAMPLE))
        if needs_sign_in(found):
            print_line("The server asked for sign-in. Run: uv run kestrel notify signin")
            return 1
        hits = mail.parse_search(found).hits
        for hit in hits[:SAMPLE]:
            text = source.call(READ, read_args(hit.id, raw=True))
            try:
                message = mail.parse_raw(text, hit.id)
            except mail.Unreadable:
                unreadable += 1
                continue
            read += 1
            with_header += message.gmail_header
            passed += message.authenticated
    except mail.Unreadable:
        print_line("Couldn't finish: the server's search reply isn't one this version can read.")
        return 1
    except SourceError as e:
        print_line(f"Couldn't finish: {e}")
        return 1
    finally:
        source.close()
    print_line(
        f"Inbox sample: {read + unreadable} messages; {read} read, {unreadable} unreadable; {with_header} carry "
        f"Gmail's own sender-check header; {passed} pass the sender check."
    )
    if with_header < CONFIRM_AT:
        print_line(
            f"NOT CONFIRMED: fewer than {CONFIRM_AT} messages carry Gmail's header. VIPs stay at digest. If your inbox "
            "has few external messages, try again later; if it stays at 0, the raw read doesn't work for your mail: "
            "that is a finding for the design (docs/telegram.md, 'Email alerts')."
        )
        return 1
    store = Store(db_path or Path((env.get("KESTREL_NOTIFY_DB") or "").strip() or DEFAULT_DB))
    try:
        store.set_flag(CHECK_FLAG, iso(datetime.now(UTC)))
    finally:
        store.close()
    print_line("CONFIRMED: Gmail's sender check is readable. VIP alerts can push (restart kestrel telegram).")
    return 0
