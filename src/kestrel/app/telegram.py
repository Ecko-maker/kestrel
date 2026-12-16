"""Telegram inside the app's process (design section 3.5).

`kestrel telegram` blocks in run_polling(). Here the same Application is started by hand inside the web server's
event loop (python-telegram-bot 22.8: initialize, start, updater.start_polling; the reverse to stop). Everything
else is reused unchanged: the TelegramBot (access checks, one Agent per chat, cards), single_instance() and its
logs/telegram.lock (so the app and a separate `kestrel telegram` can't both poll), and the reminders ticker.
"""

from __future__ import annotations

import contextlib
import os
from collections.abc import Callable
from typing import Any

from kestrel.app.profile import Profile, ProfileError
from kestrel.tracing import Tracer

NEW_CONVERSATION = "Settings changed: this is a new conversation."

# Builds the python-telegram-bot Application: (core, token) -> app. Replaced in tests.
AppBuilder = Callable[[Any, str], Any]


class TelegramService:
    def __init__(self, tracer: Tracer | None = None, app_builder: AppBuilder | None = None, lock_path: Any = None):
        self.tracer = tracer
        self.app_builder = app_builder
        self.lock_path = lock_path
        self.core: Any = None
        self._app: Any = None
        self._lock: contextlib.ExitStack | None = None

    @property
    def running(self) -> bool:
        return self.core is not None

    @property
    def busy(self) -> bool:
        return self.core is not None and self.core.busy

    async def start(self, profile: Profile, reminders: bool, turn_check: Callable[[], str | None]) -> None:
        """Settings first (nothing connects without both .env lines), then the lock, then polling."""
        try:
            from kestrel.notify.settings import NotifyConfigError, load_notify_settings
            from kestrel.telegram import bot as telegram_bot
            from kestrel.telegram.settings import TelegramConfigError, load_settings
        except ImportError:
            raise ProfileError("Telegram needs its optional extra: uv sync --extra telegram") from None
        try:
            settings = load_settings()
            notify = load_notify_settings({**os.environ, "KESTREL_NOTIFY": "on" if reminders else "off"})
        except (TelegramConfigError, NotifyConfigError) as e:
            raise ProfileError(f"Telegram: {e}") from None
        telegram_bot.setup_logging()
        core = telegram_bot.TelegramBot(
            settings.allowed_user_id,
            profile.llm,
            self.tracer or telegram_bot.TelegramTracer(),
            tools=profile.registry,
            notify=notify,
        )
        core.turn_check = turn_check
        stack = contextlib.ExitStack()
        try:
            lock_args = () if self.lock_path is None else (self.lock_path,)
            stack.enter_context(telegram_bot.single_instance(*lock_args))
        except telegram_bot.AlreadyRunning as e:
            raise ProfileError(f"Telegram: {e}") from None
        build = self.app_builder or telegram_bot.build_application
        app = build(core, settings.token)
        try:
            await app.initialize()
            await app.start()
            await core.started(app.bot)  # run_polling calls this through post_init; here it's called directly
            await app.updater.start_polling(allowed_updates=telegram_bot.ALLOWED_UPDATES, drop_pending_updates=True)
        except Exception as e:
            with contextlib.suppress(Exception):
                await app.shutdown()
            stack.close()
            raise ProfileError(f"Telegram didn't start: {type(e).__name__}") from None
        self.core, self._app, self._lock = core, app, stack

    async def reset(self, profile: Profile) -> None:
        """Apply: every chat's next message gets a new Agent from the new profile; open chats are told so."""
        if self.core is None:
            return
        for chat_id in self.core.reset(profile.llm, profile.registry):
            await self.core.say(chat_id, NEW_CONVERSATION)

    async def stop(self) -> None:
        if self.core is None:
            return
        core, app, lock = self.core, self._app, self._lock
        self.core = self._app = self._lock = None
        try:
            with contextlib.suppress(Exception):
                if app.updater is not None and app.updater.running:
                    await app.updater.stop()
            with contextlib.suppress(Exception):
                await app.stop()
            core.shutdown()
            with contextlib.suppress(Exception):
                await app.shutdown()
        finally:
            if lock is not None:
                lock.close()
