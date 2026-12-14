"""A profile: one settings snapshot made real (design section 3.2).

Each profile has its own ToolRegistry: a copy of the built-in tools, plus the opt-in tools registered into it.
Nothing is ever added to the module-global `tools.registry` (which is what the bench's default fingerprint
hashes), so switching tools on and off can't change the default agent.

The fingerprint shown is `agent_fingerprint` on the profile's own registry, without the Web fetch / time servers'
tools: the bench never starts MCP servers, so those are never part of a measured agent. The panel shows them on
their own line instead.
"""

from __future__ import annotations

import contextlib
import os
import tomllib
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from kestrel import tools as tools_module
from kestrel.app.settings import AppSettings
from kestrel.bench.runner import agent_fingerprint
from kestrel.tools import ToolRegistry

MEASURED_FILE = Path(__file__).resolve().parents[3] / "evals" / "measured.toml"

# Builds the model: (provider name) -> (llm, warnings). Replaced in tests.
LLMBuilder = Callable[[str], tuple[Any, list[str]]]
# Starts one opt-in set into a registry: (name, registry, problem) -> a manager with close(), or None.
Starter = Callable[[str, ToolRegistry, Callable[[str], None]], Any]


class ProfileError(RuntimeError):
    """The profile can't be built (a missing .env line, a server that didn't start). Nothing was changed."""


def base_registry() -> ToolRegistry:
    """The built-in tools, copied the way bench.stubs.main_registry copies them (same Tool objects)."""
    registry = ToolRegistry(tools_module.registry.timeout, tools_module.registry.max_result_chars)
    registry.tools.update({n: t for n, t in tools_module.registry.tools.items() if not t.external})
    return registry


def model_name(provider: str) -> str:
    """The model a run on this provider records, resolved like `kestrel bench run` does."""
    from kestrel.llm import PROVIDERS

    if provider == "routed":
        from kestrel.router import RouterConfig

        return RouterConfig.from_env().label()
    return os.getenv(f"{provider.upper()}_MODEL") or PROVIDERS[provider].default_model


def measured() -> dict[str, str]:
    """fingerprint -> what measured it, from evals/measured.toml."""
    try:
        data = tomllib.loads(MEASURED_FILE.read_text(encoding="utf-8"))
    except OSError, ValueError:
        return {}
    return {str(k): str(v) for k, v in data.get("fingerprints", {}).items()}


@dataclass
class Profile:
    settings: AppSettings
    llm: Any
    registry: ToolRegistry
    managers: list[Any] = field(default_factory=list)
    web_fetch_tools: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def fingerprint(self) -> dict[str, Any]:
        core = ToolRegistry(self.registry.timeout, self.registry.max_result_chars)
        core.tools.update({n: t for n, t in self.registry.tools.items() if n not in self.web_fetch_tools})
        google, data = "google" in self.settings.tools, "data" in self.settings.tools
        return agent_fingerprint(self.settings.model, model_name(self.settings.model), core, google=google, data=data)

    def describe(self) -> dict[str, Any]:
        fp = self.fingerprint()
        return {
            "fingerprint": fp["sha"],
            "measured": measured().get(fp["sha"]),
            "tool_count": fp["tool_count"],
            "web_fetch_tools": list(self.web_fetch_tools),
            "models": [{"provider": l.provider.name, "model": l.model} for l in getattr(self.llm, "llms", [])],
            "tools": [{"name": t.name, "risk": t.risk, "server": t.server} for t in self.registry.tools.values()],
            "warnings": list(self.warnings),
        }

    def close(self) -> None:
        for manager in reversed(self.managers):
            with contextlib.suppress(Exception):  # closing one server must not stop the others from closing
                manager.close()
        self.managers.clear()


def default_llm_builder(provider: str) -> tuple[Any, list[str]]:
    from kestrel.llm import build_llm

    return build_llm([provider])


def default_starter(name: str, registry: ToolRegistry, problem: Callable[[str], None]) -> Any:
    """The real servers: Google and data as the CLI starts them, and kestrel.mcp.json's servers for web_fetch."""
    from kestrel import google_tools
    from kestrel.data import load_settings as data_settings
    from kestrel.data import start as start_data

    if name == "google":
        try:
            google = google_tools.load_settings(workspace=tools_module.WORKSPACE)
        except google_tools.GoogleConfigError as e:
            raise ProfileError(f"Gmail and Calendar: {e}") from None
        return google_tools.start(google, registry, lambda server, msg: problem(google_tools.mask(msg, google.address)))
    if name == "data":
        from kestrel.data import DataConfigError

        try:
            data = data_settings(workspace=tools_module.WORKSPACE)
        except DataConfigError as e:
            raise ProfileError(f"Data tools: {e}") from None
        return start_data(data, registry, lambda server, msg: problem(msg))
    if name == "web_fetch":
        from kestrel.mcp_client import MCPManager, load_config

        try:
            config = load_config()
        except ValueError as e:
            raise ProfileError(f"Web fetch / time: {e}") from None
        if not config or not config.servers:
            return None
        manager = MCPManager.from_config(config, on_problem=lambda server, msg: problem(f"{server} {msg}"))
        manager.start()
        manager.register_tools(registry, config.safe_tools, config.capabilities)
        return manager
    raise ValueError(name)


def build_profile(
    settings: AppSettings,
    llm_builder: LLMBuilder = default_llm_builder,
    starter: Starter = default_starter,
) -> Profile:
    """Build everything a profile needs, or raise ProfileError having closed whatever it started."""
    from kestrel.llm import LLMError

    try:
        llm, warnings = llm_builder(settings.model)
    except LLMError as e:
        raise ProfileError(f"Model {settings.model}: {e}") from None
    registry = base_registry()
    profile = Profile(settings, llm, registry, warnings=list(warnings))
    problems: list[str] = []
    try:
        for name in [*settings.tools, *(["web_fetch"] if settings.web_fetch else [])]:
            before = set(registry.tools)
            manager = starter(name, registry, problems.append)
            if manager is not None:
                profile.managers.append(manager)
            added = sorted(set(registry.tools) - before)
            if name == "web_fetch":
                profile.web_fetch_tools = added
            elif not added:
                raise ProfileError(f"{name}: no tools registered" + (f" ({problems[-1]})" if problems else ""))
    except BaseException:
        profile.close()
        raise
    profile.warnings.extend(problems)
    return profile
