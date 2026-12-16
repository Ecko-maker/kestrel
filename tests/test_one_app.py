"""The one app (docs/one-app-design.md): `kestrel` alone opens the console with a Settings panel.

The two the owner asked for first: the default app is exactly the bench's default agent ed8105600ef4, and the
Web fetch / time switch is off by default. Then: opt-in fingerprints, the global registry untouched, the Groq
pause, Apply (new conversations, refused mid-turn), settings never holding or showing secrets, Telegram in the same
process, and the command line. No network, no model, no MCP server: models and servers are fakes or the bench's
own stubs.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

import kestrel
from kestrel import tools as tools_module
from kestrel.agent import Agent
from kestrel.app import guard
from kestrel.app import profile as profile_module
from kestrel.app import settings as app_settings
from kestrel.app.profile import Profile, ProfileError, base_registry, build_profile
from kestrel.app.runtime import BUSY, AppRuntime
from kestrel.app.settings import AppSettings, SettingsError
from kestrel.app.telegram import NEW_CONVERSATION, TelegramService
from kestrel.approval import ApprovalGate
from kestrel.bench.runner import agent_fingerprint
from kestrel.tools import ToolRegistry
from kestrel.tracing import Tracer
from kestrel.web.app import WebConfig, create_app

# 8a8174d8f17d and b76a43765a4f until rules tiers-v2.3 and the /remind line (D-pending-agent-behaviour)
DEFAULT = {"sha": "ed8105600ef4", "tools": "ede3efa38c54", "system_prompt": "1bde90c3f053", "tool_count": 10}
GOOGLE = "2a41fc35f4f7"  # the data agent's fingerprints are pinned in test_data_optin.py: the app has no data switch
TOKEN = "test-token"
BASE = "http://127.0.0.1:8765"
CANARY = "KCAN-one-app-canary-7f3a"
SECRET_VARS = (
    "GEMINI_API_KEY",
    "GROQ_API_KEY",
    "GOOGLE_OAUTH_CLIENT_ID",
    "GOOGLE_OAUTH_CLIENT_SECRET",
    "USER_GOOGLE_EMAIL",
    "TELEGRAM_BOT_TOKEN",
    "TELEGRAM_ALLOWED_USER_ID",
)


@pytest.fixture(autouse=True)
def plain_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The fingerprint reads <PROVIDER>_MODEL and KESTREL_REQUEST_TIMEOUT; .env isn't loaded in tests anyway."""
    for name in ("GROQ_MODEL", "GEMINI_MODEL", "OLLAMA_MODEL", "KESTREL_REQUEST_TIMEOUT", "KESTREL_PROVIDERS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("KESTREL_RUNS_DIR", str(tmp_path / "no-runs-folder"))


class FakeLLM:
    supports_streaming = False
    last_provider = "fake"
    model = "fake-model"

    def __init__(self, *texts: str):
        self.texts = list(texts)

    def chat(self, messages: list[dict], tools: Any = None, on_text: Any = None) -> dict:
        return {"role": "assistant", "content": self.texts.pop(0) if self.texts else "ok"}


def fake_llm_builder(provider: str) -> tuple[Any, list[str]]:
    return FakeLLM("first", "second", "third"), []


class Recorder:
    """A starter that records what it was asked to start; never a real server."""

    def __init__(self) -> None:
        self.started: list[str] = []
        self.closed: list[str] = []

    def __call__(self, name: str, registry: ToolRegistry, problem: Any) -> Any:
        self.started.append(name)
        if name == "google":
            from kestrel.bench.stubs import register_google_stubs

            register_google_stubs(registry, {}, [])
        elif name == "web_fetch":
            registry.register_external(
                "fetch__fetch",
                lambda **args: "page",
                "Fetch a URL.",
                {"type": "object", "properties": {"url": {"type": "string"}}, "required": ["url"]},
                server="fetch",
            )
        recorder = self

        class Manager:
            def close(self) -> None:
                recorder.closed.append(name)

        return Manager()


# --- the owner's two: the default is the measured agent, and Web fetch / time is off ---------------------------


def test_the_default_app_is_exactly_the_bench_default_agent() -> None:
    """Default settings on groq build a registry whose fingerprint is the bench's default, byte for byte."""
    recorder = Recorder()
    profile = build_profile(AppSettings(model="groq"), fake_llm_builder, recorder)
    fp = profile.fingerprint()
    assert {k: fp[k] for k in DEFAULT} == DEFAULT
    assert recorder.started == []  # no opt-in set and no MCP server was started
    assert profile.web_fetch_tools == []
    assert fp == agent_fingerprint("groq", "openai/gpt-oss-120b")  # the very dict the bench records
    # ed8105600ef4 has no pinned main-suite results yet, so the app must not call it measured. When they are pinned
    # and evals/measured.toml gets its line, this becomes `assert profile.describe()["measured"]` again.
    assert profile.describe()["measured"] is None


def test_web_fetch_time_is_off_by_default(tmp_path: Path) -> None:
    assert AppSettings().web_fetch is False
    assert app_settings.default_settings({}).web_fetch is False
    assert app_settings.load(tmp_path / "missing.json", {}).web_fetch is False  # no file: the defaults
    assert app_settings.parse({"model": "groq"}).web_fetch is False  # a saved file without the key
    defaults = app_settings.default_settings({})
    assert (defaults.tools, defaults.telegram, defaults.reminders, defaults.wake) == ((), False, False, False)


def test_web_fetch_on_is_listed_apart_and_left_out_of_the_fingerprint() -> None:
    recorder = Recorder()
    profile = build_profile(AppSettings(model="groq", web_fetch=True), fake_llm_builder, recorder)
    assert recorder.started == ["web_fetch"]
    assert profile.web_fetch_tools == ["fetch__fetch"]
    assert "fetch__fetch" in profile.registry.tools  # the live agent has it...
    assert profile.fingerprint()["sha"] == DEFAULT["sha"]  # ...the measured core doesn't
    assert profile.describe()["web_fetch_tools"] == ["fetch__fetch"]


def test_the_google_profile_matches_the_bench_fingerprint() -> None:
    profile = build_profile(AppSettings(model="groq", tools=("google",)), fake_llm_builder, Recorder())
    assert profile.fingerprint()["sha"] == GOOGLE


def test_the_data_tools_are_not_offered(tmp_path: Path) -> None:
    """Measured, failed R4, not shipped (owner decision 2026-12-15): no switch, no .env line, no "measured" label,
    and a settings file or a request that names them is refused with the reason."""
    assert app_settings.TOOL_SETS == ("google",) and "data" not in app_settings.env_status()
    assert "05beb66a49d3" not in profile_module.measured()
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"model": "groq", "tools": ["google", "data"]}), encoding="utf-8")
    with pytest.raises(SettingsError, match=r"failed their quality gate.*fix or delete it"):
        app_settings.load(path)
    with pytest.raises(SettingsError, match="aren't offered in the app"):
        AppSettings().with_changes({"tools": ["data"]})
    with pytest.raises(ValueError, match="data"):
        profile_module.default_starter("data", ToolRegistry(), lambda message: None)


def test_the_global_registry_is_untouched() -> None:
    before = dict(tools_module.registry.tools)
    for settings in (
        AppSettings(model="groq", tools=("google",), web_fetch=True),
        AppSettings(model="groq"),
    ):
        build_profile(settings, fake_llm_builder, Recorder()).close()
    assert tools_module.registry.tools == before
    assert agent_fingerprint("groq", "openai/gpt-oss-120b")["sha"] == DEFAULT["sha"]
    assert base_registry().tools == {n: t for n, t in before.items() if not t.external}


def test_unmeasured_combinations_say_so() -> None:
    profile = build_profile(AppSettings(model="gemini"), fake_llm_builder, Recorder())
    assert profile.describe()["measured"] is None


def test_a_failed_opt_in_closes_what_started_and_raises() -> None:
    recorder = Recorder()

    def starter(name: str, registry: ToolRegistry, problem: Any) -> Any:
        if name == "web_fetch":
            raise ProfileError("Web fetch / time: the server didn't start")
        return recorder(name, registry, problem)

    with pytest.raises(ProfileError, match="Web fetch"):
        build_profile(AppSettings(model="groq", tools=("google",), web_fetch=True), fake_llm_builder, starter)
    assert recorder.closed == ["google"]


# --- settings: positions only, never secrets ------------------------------------------------------------------


def test_settings_round_trip_and_hold_no_secret(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in SECRET_VARS:
        monkeypatch.setenv(name, CANARY)
    path = tmp_path / ".kestrel" / "settings.json"
    settings = AppSettings(model="groq", tools=("google",), telegram=True, reminders=True)
    app_settings.save(settings, path)
    assert app_settings.load(path) == settings
    text = path.read_text(encoding="utf-8")
    assert CANARY not in text
    assert set(json.loads(text)) == set(app_settings.FIELDS)


@pytest.mark.parametrize(
    ("data", "message"),
    [
        ({"model": "gpt"}, "model must be one of"),
        ({"tools": ["shell"]}, "tools must be a list"),
        ({"tools": ["data"]}, "failed their quality gate"),
        ({"api_key": "x"}, "unknown setting"),
        ({"wake": "yes"}, "wake must be true or false"),
        ({"reminders": True}, "switch Telegram on first"),
        ({"version": 2}, "settings version"),
        ([], "JSON object"),
    ],
)
def test_unknown_or_wrong_settings_are_refused(data: Any, message: str) -> None:
    with pytest.raises(SettingsError, match=message):
        app_settings.parse(data)


def test_an_unreadable_settings_file_is_refused_not_guessed(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(SettingsError, match="fix or delete it"):
        app_settings.load(path)


def test_env_status_is_booleans_only(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in SECRET_VARS:
        monkeypatch.setenv(name, CANARY)
    monkeypatch.setenv("GEMINI_API_KEY", "")
    status = app_settings.env_status()
    assert CANARY not in json.dumps(status)
    assert status["gemini"] == {"GEMINI_API_KEY": False} and status["groq"] == {"GROQ_API_KEY": True}
    assert all(isinstance(v, bool) for lines in status.values() for v in lines.values())


def test_settings_folder_is_git_ignored() -> None:
    ignored = (Path(__file__).resolve().parents[1] / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert "/.kestrel/" in ignored


# --- the Groq pause ----------------------------------------------------------------------------------------------


def results(tmp_path: Path) -> Path:
    folder = tmp_path / "evals" / "results"
    folder.mkdir(parents=True)
    return folder


def test_a_live_queue_lock_pauses_groq(tmp_path: Path) -> None:
    folder = results(tmp_path)
    (folder / "data-queue.lock").write_text(f"{os.getpid()}\r\n", encoding="ascii")  # as Set-Content writes it
    lock = guard.live_lock(folder)
    assert lock == guard.LiveLock("data-queue.lock", os.getpid())
    assert "data-queue.lock" in guard.pause_message(lock)


def test_a_stale_lock_does_not_pause_groq(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = results(tmp_path)
    (folder / "data-queue.lock").write_text("2408", encoding="ascii")
    monkeypatch.setattr(guard, "pid_alive", lambda pid: False)
    assert guard.live_lock(folder) is None


def test_a_bench_run_lock_pauses_groq(tmp_path: Path) -> None:
    folder = results(tmp_path)
    (folder / "data-a2-main-x1.json.lock").write_text(json.dumps({"pid": os.getpid(), "host": "x"}), "utf-8")
    assert guard.live_lock(folder) == guard.LiveLock("data-a2-main-x1.json.lock", os.getpid())


def test_the_guard_reads_only_lock_files(tmp_path: Path) -> None:
    """Never the queue's log or a results file: an open handle on data-queue.log stops the queue (2026-12-13)."""
    folder = results(tmp_path)
    for name in ("data-queue.log", "data-a2-main-x1.json", "data-a2-main-x1.md", "notes.lock.txt"):
        (folder / name).write_text("x", encoding="utf-8")
    (folder / "google-after-queue.lock").write_text("1", encoding="ascii")
    (folder / "b.json.lock").write_text("{}", encoding="utf-8")
    assert [p.name for p in guard.lock_paths(folder)] == ["google-after-queue.lock", "b.json.lock"]


def test_only_groq_and_routed_are_paused(tmp_path: Path) -> None:
    folder = results(tmp_path)
    (folder / "data-queue.lock").write_text(str(os.getpid()), encoding="ascii")
    for model, paused in (("groq", True), ("routed", True), ("gemini", False), ("ollama", False), ("demo", False)):
        runtime = AppRuntime(AppSettings(model=model), runs_folder=folder)
        assert (runtime.turn_refusal() is not None) is paused, model


# --- Apply -------------------------------------------------------------------------------------------------------


def make_runtime(tmp_path: Path, settings: AppSettings | None = None, **kwargs: Any) -> AppRuntime:
    return AppRuntime(
        settings or AppSettings(model="demo"),
        settings_path=tmp_path / ".kestrel" / "settings.json",
        llm_builder=fake_llm_builder,
        starter=kwargs.pop("starter", Recorder()),
        runs_folder=tmp_path / "runs",
        **kwargs,
    )


def test_apply_builds_a_new_profile_saves_and_closes_the_old(tmp_path: Path) -> None:
    recorder = Recorder()
    runtime = make_runtime(tmp_path, AppSettings(model="demo", web_fetch=True), starter=recorder)
    events: list[dict] = []

    async def scenario() -> dict:
        await runtime.start()
        runtime.on_applied = events.append
        first = runtime.profile
        result = await runtime.apply({"model": "gemini", "web_fetch": False})
        assert runtime.profile is not first
        return result

    result = asyncio.run(scenario())
    assert result["ok"] and result["settings"]["model"] == "gemini"
    assert recorder.closed == ["web_fetch"]  # the old profile's server
    assert events == [{"type": "settings_changed", "version": 1}]
    assert app_settings.load(tmp_path / ".kestrel" / "settings.json").model == "gemini"


def test_apply_is_refused_while_a_turn_runs(tmp_path: Path) -> None:
    runtime = make_runtime(tmp_path)

    async def scenario() -> dict:
        await runtime.start()
        runtime.begin_turn()
        return await runtime.apply({"model": "gemini"})

    result = asyncio.run(scenario())
    assert result == {"ok": False, "error": BUSY}
    assert runtime.settings.model == "demo" and runtime.version == 0


def test_a_profile_that_fails_keeps_the_old_one(tmp_path: Path) -> None:
    def starter(name: str, registry: ToolRegistry, problem: Any) -> Any:
        raise ProfileError("Gmail and Calendar: GOOGLE_OAUTH_CLIENT_ID is missing")

    runtime = make_runtime(tmp_path, starter=starter)

    async def scenario() -> tuple[Profile | None, dict]:
        await runtime.start()
        old = runtime.profile
        return old, await runtime.apply({"tools": ["google"]})

    old, result = asyncio.run(scenario())
    assert not result["ok"] and "GOOGLE_OAUTH_CLIENT_ID" in result["error"]
    assert runtime.profile is old and runtime.settings.tools == ()
    assert not (tmp_path / ".kestrel" / "settings.json").exists()


def test_bad_changes_are_refused_before_anything_starts(tmp_path: Path) -> None:
    recorder = Recorder()
    runtime = make_runtime(tmp_path, starter=recorder)
    result = asyncio.run(runtime.apply({"model": "claude"}))
    assert not result["ok"] and recorder.started == []


# --- the console: settings API and new conversations ---------------------------------------------------------


def app_client(tmp_path: Path, runtime: AppRuntime) -> TestClient:
    tracer = Tracer(tmp_path / "traces.db", record_content=True, prices={})

    def make_agent(on_event: Any, approver: Any) -> Agent:
        assert runtime.profile is not None
        return Agent(
            runtime.profile.llm,
            tools=runtime.profile.registry,
            on_event=on_event,
            tracer=tracer,
            gate=ApprovalGate(approver, log_path=tmp_path / "approvals.jsonl"),
        )

    config = WebConfig(token=TOKEN, port=8765, static_dir=None, extra_hosts=("testserver",))
    return TestClient(create_app(make_agent, tracer, config, runtime=runtime), base_url=BASE)


def until(ws: Any, kind: str) -> list[dict]:
    seen = []
    for _ in range(200):
        event = ws.receive_json()
        seen.append(event)
        if event["type"] == kind:
            return seen
    raise AssertionError(kind)


def test_the_settings_api_never_carries_a_secret(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in SECRET_VARS:
        monkeypatch.setenv(name, CANARY)
    with app_client(tmp_path, make_runtime(tmp_path)) as client:
        headers = {"Authorization": f"Bearer {TOKEN}"}
        state = client.get("/api/settings", headers=headers)
        session = client.get("/api/session", headers=headers)
        applied = client.post("/api/settings", json={"model": "gemini"}, headers=headers)
        refused = client.post("/api/settings", json={"model": "nope"}, headers=headers)
    assert state.status_code == 200 and applied.status_code == 200 and refused.status_code == 409
    for response in (state, session, applied, refused):
        assert CANARY not in response.text
    assert state.json()["profile"]["fingerprint"] and state.json()["env"]["groq"] == {"GROQ_API_KEY": True}


def test_apply_starts_a_new_conversation_in_the_console(tmp_path: Path) -> None:
    runtime = make_runtime(tmp_path)
    with app_client(tmp_path, runtime) as client, client.websocket_connect(f"/ws?token={TOKEN}") as ws:
        first = ws.receive_json()
        ws.send_json({"type": "user_message", "text": "hello"})
        until(ws, "done")
        applied = client.post("/api/settings", json={"tools": []}, headers={"Authorization": f"Bearer {TOKEN}"})
        assert applied.json()["ok"]
        assert until(ws, "settings_changed")[-1]["version"] == 1
        ws.send_json({"type": "user_message", "text": "hello again"})
        second = until(ws, "ready")[-1]
        until(ws, "done")
    assert first["type"] == "ready" and second["session_id"] != first["session_id"]  # a new Agent, a fresh Session


def test_the_console_refuses_a_groq_turn_while_a_measurement_runs(tmp_path: Path) -> None:
    runs = tmp_path / "runs"
    runs.mkdir()
    (runs / "data-queue.lock").write_text(str(os.getpid()), encoding="ascii")
    runtime = make_runtime(tmp_path, AppSettings(model="groq"))
    with app_client(tmp_path, runtime) as client, client.websocket_connect(f"/ws?token={TOKEN}") as ws:
        ws.receive_json()
        ws.send_json({"type": "user_message", "text": "hello"})
        error = until(ws, "error")[-1]
    assert "Groq is paused" in error["message"] and "data-queue.lock" in error["message"]
    assert runtime.busy is False


def test_kestrel_web_has_no_settings_endpoint(tmp_path: Path) -> None:
    """`kestrel web` passes no runtime: it behaves exactly as before."""
    tracer = Tracer(tmp_path / "traces.db", record_content=True, prices={})
    config = WebConfig(token=TOKEN, port=8765, static_dir=None, extra_hosts=("testserver",))
    with TestClient(create_app(lambda e, a: None, tracer, config), base_url=BASE) as client:  # type: ignore[arg-type,return-value]
        assert client.get("/api/settings", headers={"Authorization": f"Bearer {TOKEN}"}).status_code == 404


# --- Telegram in the same process -----------------------------------------------------------------------------


class FakeUpdater:
    running = False

    async def start_polling(self, **kwargs: Any) -> None:
        self.running = True
        self.kwargs = kwargs

    async def stop(self) -> None:
        self.running = False


class FakeApplication:
    def __init__(self) -> None:
        self.updater = FakeUpdater()
        self.bot = object()
        self.calls: list[str] = []

    async def initialize(self) -> None:
        self.calls.append("initialize")

    async def start(self) -> None:
        self.calls.append("start")

    async def stop(self) -> None:
        self.calls.append("stop")

    async def shutdown(self) -> None:
        self.calls.append("shutdown")


class FakeOutbox:
    def __init__(self) -> None:
        self.sent: list[tuple[int, str]] = []

    async def send(self, chat_id: int, text: str, **kwargs: Any) -> Any:
        self.sent.append((chat_id, text))


def test_telegram_starts_resets_and_stops_inside_the_loop(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("telegram")
    from kestrel.telegram import bot as telegram_bot

    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123456:" + "A" * 35)
    monkeypatch.setenv("TELEGRAM_ALLOWED_USER_ID", "42")
    built: list[FakeApplication] = []

    def app_builder(core: Any, token: str) -> FakeApplication:
        built.append(FakeApplication())
        return built[-1]

    outbox = FakeOutbox()
    monkeypatch.setattr(telegram_bot, "Outbox", lambda bot, loop: outbox)
    lock = tmp_path / "telegram.lock"
    service = TelegramService(Tracer(tmp_path / "t.db", prices={}), app_builder=app_builder, lock_path=lock)
    profile = build_profile(AppSettings(model="demo"), fake_llm_builder, Recorder())
    other = build_profile(AppSettings(model="gemini"), fake_llm_builder, Recorder())

    async def scenario() -> None:
        await service.start(profile, reminders=False, turn_check=lambda: None)
        assert service.running and lock.exists()
        assert built[0].calls == ["initialize", "start"] and built[0].updater.running
        assert built[0].updater.kwargs["drop_pending_updates"] is True
        service.core.new_chat(42)
        await service.reset(other)
        assert service.core.chats == {} and service.core.llm is other.llm and service.core.tools is other.registry
        await service.stop()

    asyncio.run(scenario())
    assert not service.running and not lock.exists()
    assert (42, NEW_CONVERSATION) in outbox.sent
    assert built[0].calls[-2:] == ["stop", "shutdown"]


def test_telegram_without_its_env_lines_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("telegram")
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TELEGRAM_ALLOWED_USER_ID", raising=False)
    profile = build_profile(AppSettings(model="demo"), fake_llm_builder, Recorder())
    with pytest.raises(ProfileError, match="Telegram"):
        asyncio.run(TelegramService().start(profile, reminders=False, turn_check=lambda: None))


def test_telegram_turns_get_the_same_groq_pause(tmp_path: Path) -> None:
    pytest.importorskip("telegram")
    from kestrel.telegram import bot as telegram_bot

    outbox = FakeOutbox()
    core = telegram_bot.TelegramBot(42, FakeLLM(), Tracer(tmp_path / "t.db", prices={}))
    core._outbox = outbox  # type: ignore[assignment]
    core.turn_check = lambda: "Groq is paused while a measurement runs (data-queue.lock)."

    class User:
        id = 42

    class Chat:
        id = 42
        type = "private"

    class Message:
        from_user, chat = User(), Chat()
        forward_origin = None
        reply_to_message = None
        text = "hello"

    asyncio.run(core.on_message(Message()))
    assert outbox.sent == [(42, "Groq is paused while a measurement runs (data-queue.lock).")]
    assert not core.busy


def test_kestrel_telegram_is_unchanged_without_a_turn_check(tmp_path: Path) -> None:
    pytest.importorskip("telegram")
    from kestrel.telegram import bot as telegram_bot

    core = telegram_bot.TelegramBot(42, FakeLLM(), Tracer(tmp_path / "t.db", prices={}))
    assert core.turn_check is None


def test_apply_is_refused_while_a_telegram_run_is_in_progress(tmp_path: Path) -> None:
    class BusyTelegram(TelegramService):
        @property
        def busy(self) -> bool:
            return True

    runtime = make_runtime(tmp_path, telegram=BusyTelegram())
    assert asyncio.run(runtime.apply({"model": "gemini"})) == {"ok": False, "error": BUSY}


# --- the command line (owner decision Q1) -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("argv", "expected"),
    [
        ([], "app"),
        (["app", "--no-open"], "app"),
        (["chat"], "chat"),
        (["--provider", "demo"], "chat"),
        (["--tools", "data"], "chat"),
        (["web"], "web"),
        (["telegram"], "telegram"),
    ],
)
def test_bare_kestrel_opens_the_app_and_flags_keep_terminal_chat(
    argv: list[str], expected: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[str] = []
    monkeypatch.setattr(sys, "argv", ["kestrel", *argv])
    monkeypatch.setattr(kestrel, "load_dotenv", lambda: None)
    monkeypatch.setattr(kestrel, "run_app", lambda args: seen.append("app"))
    monkeypatch.setattr(kestrel, "run_web", lambda args, tracer: seen.append("web"))
    monkeypatch.setattr(kestrel, "run_telegram", lambda args: seen.append("telegram"))
    monkeypatch.setattr(kestrel, "chat", lambda llm, tracer, args: seen.append("chat"))
    monkeypatch.setattr(kestrel, "start_mcp", lambda: None)
    monkeypatch.setattr(kestrel, "start_data", lambda args: None)
    monkeypatch.setattr(kestrel.data_tools, "load_settings", lambda **kw: None)
    monkeypatch.setattr(kestrel, "Tracer", lambda: None)
    monkeypatch.setattr(kestrel, "build_llm", lambda *a, **k: (FakeLLM(), []))  # no key, no network
    kestrel.main()
    assert seen == [expected]


def test_the_vscode_gemini_launch_uses_chat() -> None:
    launch = json.loads((Path(__file__).resolve().parents[1] / ".vscode" / "launch.json").read_text("utf-8"))
    gemini = next(c for c in launch["configurations"] if c["name"] == "Kestrel (Gemini)")
    assert gemini["args"] == ["chat"]
