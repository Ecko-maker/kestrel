"""The app's saved settings: `.kestrel/settings.json` in the project folder, git-ignored (owner decision Q3).

Only switch positions and provider names live here. Keys, tokens, addresses, user ids and paths stay in `.env`;
the panel reports them as set / not set (env_status). A missing file means the defaults; an unreadable file, an
unknown key or an unknown value is refused with a message, never guessed.
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any

SETTINGS_FILE = Path(".kestrel") / "settings.json"
VERSION = 1
MODELS = ("demo", "gemini", "groq", "ollama", "routed")
TOOL_SETS = ("google",)
# The data tools failed their quality gate (owner decision 2026-12-15, evals/reports/data-verdict-2026-12-15.md):
# not shipped, so the app doesn't offer them, and a settings file or request that names them is refused.
DATA_NOT_SHIPPED = (
    "the data tools aren't offered in the app: they were measured and failed their quality gate (2026-12-15); "
    'remove "data" from tools'
)
FIELDS = ("version", "model", "tools", "web_fetch", "telegram", "reminders", "wake")

# Names of the .env lines each switch needs. The panel shows only whether each is set, never a value.
ENV_NEEDS: dict[str, tuple[str, ...]] = {
    "gemini": ("GEMINI_API_KEY",),
    "groq": ("GROQ_API_KEY",),
    "routed": ("GROQ_API_KEY",),  # the teacher; the student is local
    "google": ("GOOGLE_OAUTH_CLIENT_ID", "GOOGLE_OAUTH_CLIENT_SECRET", "USER_GOOGLE_EMAIL"),
    "telegram": ("TELEGRAM_BOT_TOKEN", "TELEGRAM_ALLOWED_USER_ID"),
}


class SettingsError(ValueError):
    """The settings file or a requested change can't be used. The message says what to fix."""


@dataclass(frozen=True)
class AppSettings:
    model: str = "gemini"
    tools: tuple[str, ...] = ()
    web_fetch: bool = False  # the kestrel.mcp.json servers (fetch, time): off, so the default is the measured agent
    telegram: bool = False
    reminders: bool = False  # needs telegram
    wake: bool = False
    version: int = field(default=VERSION)

    def to_json(self) -> dict[str, Any]:
        data = asdict(self)
        data["tools"] = list(self.tools)
        return data

    def with_changes(self, changes: Mapping[str, Any]) -> AppSettings:
        return parse({**self.to_json(), **changes})


def default_settings(env: Mapping[str, str] = os.environ) -> AppSettings:
    """Model: the first provider of KESTREL_PROVIDERS (default gemini), as the other commands start with;
    everything else off."""
    first = (env.get("KESTREL_PROVIDERS") or "gemini").split(",")[0].strip().lower()
    return AppSettings(model=first if first in MODELS else "gemini")


def parse(data: Any) -> AppSettings:
    if not isinstance(data, dict):
        raise SettingsError("the settings must be a JSON object")
    unknown = sorted(set(data) - set(FIELDS))
    if unknown:
        raise SettingsError(f"unknown setting(s) {unknown}; known: {', '.join(FIELDS)}")
    if data.get("version", VERSION) != VERSION:
        raise SettingsError(f"settings version {data.get('version')!r} isn't {VERSION}")
    model = data.get("model", "gemini")
    if model not in MODELS:
        raise SettingsError(f"model must be one of {', '.join(MODELS)}, not {model!r}")
    tools = data.get("tools", [])
    if isinstance(tools, list) and "data" in tools:
        raise SettingsError(DATA_NOT_SHIPPED)
    if not isinstance(tools, list) or any(t not in TOOL_SETS for t in tools):
        raise SettingsError(f"tools must be a list of {', '.join(TOOL_SETS)}")
    flags = {}
    for name in ("web_fetch", "telegram", "reminders", "wake"):
        value = data.get(name, False)
        if not isinstance(value, bool):
            raise SettingsError(f"{name} must be true or false")
        flags[name] = value
    if flags["reminders"] and not flags["telegram"]:
        raise SettingsError("reminders arrive in Telegram: switch Telegram on first")
    ordered = tuple(t for t in TOOL_SETS if t in tools)
    return replace(AppSettings(), model=model, tools=ordered, **flags)


def load(path: Path = SETTINGS_FILE, env: Mapping[str, str] = os.environ) -> AppSettings:
    if not path.exists():
        return default_settings(env)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise SettingsError(f"{path} can't be read ({type(e).__name__}); fix or delete it") from None
    try:
        return parse(data)
    except SettingsError as e:
        raise SettingsError(f"{path}: {e}; fix or delete it") from None


def save(settings: AppSettings, path: Path = SETTINGS_FILE) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(settings.to_json(), indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def env_status(env: Mapping[str, str] = os.environ) -> dict[str, dict[str, bool]]:
    """For each switch, whether each .env line it needs is set: booleans only, never a value or its length."""
    return {
        switch: {name: bool((env.get(name) or "").strip()) for name in names} for switch, names in ENV_NEEDS.items()
    }
