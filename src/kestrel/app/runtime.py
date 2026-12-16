"""The app's state: the current profile, Apply, and the Telegram and wake switches (design section 3.2).

Apply, in order:
1. refused while any conversation has a turn running (a waiting card is part of its turn; owner decision Q4);
2. the new profile is built (model, fresh registry, servers); if that fails, the old one stays;
3. Telegram is started, stopped or reset to match;
4. every console conversation ends (a `settings_changed` event; each tab builds a new Agent before its next
   turn), and the old profile's servers are closed;
5. the settings are saved.

Taint lives in each Agent's Session, and every Apply makes new Agents: no Session is copied or reused.
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from kestrel.app import guard
from kestrel.app import settings as app_settings
from kestrel.app.profile import LLMBuilder, Profile, ProfileError, Starter, build_profile
from kestrel.app.settings import AppSettings, SettingsError
from kestrel.app.telegram import TelegramService

BUSY = "Finish or answer the current request first: settings change only between turns."

# (settings) -> the wake service to attach, or raise ProfileError. Replaced in tests.
WakeBuilder = Callable[[], Any]


class AppRuntime:
    def __init__(
        self,
        initial: AppSettings,
        *,
        settings_path: Path = app_settings.SETTINGS_FILE,
        llm_builder: LLMBuilder | None = None,
        starter: Starter | None = None,
        telegram: TelegramService | None = None,
        wake_builder: WakeBuilder | None = None,
        runs_folder: Path | None = None,
    ):
        self.settings = initial
        self.settings_path = settings_path
        self._build_kwargs: dict[str, Any] = {}
        if llm_builder is not None:
            self._build_kwargs["llm_builder"] = llm_builder
        if starter is not None:
            self._build_kwargs["starter"] = starter
        self.telegram = telegram or TelegramService()
        self.wake_builder = wake_builder
        self.runs_folder = runs_folder
        self.profile: Profile | None = None
        self.problem: str | None = None  # why chat is unavailable (the profile didn't build)
        self.version = 0  # bumped by every Apply; a console conversation older than this is ended
        self._turns = 0
        self._turns_lock = threading.Lock()
        self._apply_lock = asyncio.Lock()
        self.on_applied: Callable[[dict], None] | None = None  # the web app broadcasts settings_changed
        self.attach_wake: Callable[[Any], None] | None = None  # set by the web app
        self.detach_wake: Callable[[], None] | None = None
        self.wake_problem: str | None = None

    # --- turns -------------------------------------------------------------------------------

    def begin_turn(self) -> None:
        with self._turns_lock:
            self._turns += 1

    def end_turn(self) -> None:
        with self._turns_lock:
            self._turns = max(0, self._turns - 1)

    @property
    def busy(self) -> bool:
        return self._turns > 0 or self.telegram.busy

    def turn_refusal(self) -> str | None:
        """Why the next turn can't start on this profile: Groq paused during a measurement (Q8), or None."""
        if self.settings.model not in guard.GROQ_MODELS:
            return None
        lock = guard.live_lock(self.runs_folder)
        return guard.pause_message(lock) if lock is not None else None

    # --- lifecycle ---------------------------------------------------------------------------

    async def start(self) -> None:
        """The saved settings at startup. A profile that can't be built leaves chat off with the reason shown;
        a failed Telegram or wake switch is reported and switched off, never fatal."""
        try:
            self.profile = await asyncio.to_thread(build_profile, self.settings, **self._build_kwargs)
        except ProfileError as e:
            self.problem = str(e)
            return
        await self._sync_channels(None, self.settings)

    async def stop(self) -> None:
        await self.telegram.stop()
        if self.detach_wake is not None:
            self.detach_wake()
        if self.profile is not None:
            self.profile.close()

    async def apply(self, changes: dict[str, Any]) -> dict[str, Any]:
        """Returns {"ok": True, ...state} or {"ok": False, "error": ...}; on an error nothing changed."""
        async with self._apply_lock:
            try:
                new = self.settings.with_changes(changes)
            except SettingsError as e:
                return {"ok": False, "error": str(e)}
            if self.busy:
                return {"ok": False, "error": BUSY}
            try:
                profile = await asyncio.to_thread(build_profile, new, **self._build_kwargs)
            except ProfileError as e:
                return {"ok": False, "error": str(e)}
            if self.busy:  # a turn started while the profile was building: keep the old one
                profile.close()
                return {"ok": False, "error": BUSY}
            old, old_settings = self.profile, self.settings
            self.profile, self.settings, self.problem = profile, new, None
            self.version += 1
            await self._sync_channels(old_settings, new)
            if old is not None:
                await asyncio.to_thread(old.close)
            app_settings.save(self.settings, self.settings_path)  # a switch that failed to start is saved off
            state = self.state()
            if self.on_applied is not None:
                self.on_applied({"type": "settings_changed", "version": self.version})
            return {"ok": True, **state}

    async def _sync_channels(self, old: AppSettings | None, new: AppSettings) -> None:
        assert self.profile is not None
        telegram_same = old is not None and (old.telegram, old.reminders) == (new.telegram, new.reminders)
        if self.telegram.running and not (new.telegram and telegram_same):
            await self.telegram.stop()
        if new.telegram and self.telegram.running:
            await self.telegram.reset(self.profile)
        elif new.telegram:
            try:
                await self.telegram.start(self.profile, new.reminders, self.turn_refusal)
            except ProfileError as e:
                self.settings = new = _switched_off(new, telegram=False, reminders=False)
                self.profile.warnings.append(str(e))
        if old is None or old.wake != new.wake:
            self._sync_wake(new)

    def _sync_wake(self, new: AppSettings) -> None:
        self.wake_problem = None
        if not new.wake:
            if self.detach_wake is not None:
                self.detach_wake()
            return
        if self.wake_builder is None or self.attach_wake is None:
            return
        try:
            service = self.wake_builder()
        except ProfileError as e:
            self.wake_problem = str(e)
            self.settings = _switched_off(self.settings, wake=False)
            return
        self.attach_wake(service)

    # --- what the panel shows ----------------------------------------------------------------

    def state(self) -> dict[str, Any]:
        lock = guard.live_lock(self.runs_folder)
        return {
            "settings": self.settings.to_json(),
            "version": self.version,
            "busy": self.busy,
            "problem": self.problem,
            "profile": self.profile.describe() if self.profile is not None else None,
            "env": app_settings.env_status(),
            "groq_paused": guard.pause_message(lock) if lock is not None else None,
            "telegram_running": self.telegram.running,
            "wake_problem": self.wake_problem,
        }


def _switched_off(
    settings: AppSettings, *, telegram: bool | None = None, reminders: bool | None = None, wake: bool | None = None
) -> AppSettings:
    """The settings with a switch that failed to start turned off (it's reported, never fatal)."""
    from dataclasses import replace

    return replace(
        settings,
        telegram=settings.telegram if telegram is None else telegram,
        reminders=settings.reminders if reminders is None else reminders,
        wake=settings.wake if wake is None else wake,
    )
