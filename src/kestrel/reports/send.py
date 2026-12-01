"""The one send path (design section 5): to TELEGRAM_ALLOWED_USER_ID's private chat, nowhere else.

`ReportSender` takes the chat id from the Telegram settings once, at construction; `send()` has no recipient argument
and reports.toml has no recipient key, so nothing in a report, a config or a command can change where it goes. Every
send is plain text (no parse_mode), link previews off (the outbox's default), silent, and protected unless the report
says `protect = false`. Telegram's own entity scan of the sent message is checked as reminders do: anything tappable
is logged as a defang bug.
"""

from __future__ import annotations

import logging
from typing import Any

from kestrel.notify.defang import tappable_entities

log = logging.getLogger("kestrel.telegram")


class ReportSender:
    def __init__(self, outbox: Any, allowed_user_id: int):
        self._outbox = outbox
        self._chat_id = allowed_user_id  # a private chat's id is the user's id

    async def send(self, text: str, *, protect: bool = True) -> int | None:
        sent = await self._outbox.send(self._chat_id, text, disable_notification=True, protect_content=protect)
        if found := tappable_entities(sent):
            log.warning("a report went out with tappable %s: defang bug (design section 4)", ", ".join(found))
        return getattr(sent, "message_id", None)


async def send_once(token: str, allowed_user_id: int, text: str, *, protect: bool = True) -> int | None:
    """`kestrel report send`: one message through a short-lived Bot (no polling, so it doesn't compete with a running
    `kestrel telegram`)."""
    import asyncio

    from telegram import Bot

    from kestrel.telegram.outbox import Outbox

    async with Bot(token) as bot:
        return await ReportSender(Outbox(bot, asyncio.get_running_loop()), allowed_user_id).send(text, protect=protect)
