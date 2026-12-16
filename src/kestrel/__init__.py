"""Kestrel: a personal AI agent. Command line: chat, web console, traces, and KestrelBench."""

import argparse
import io
import json
import os
import sys
from pathlib import Path

from dotenv import load_dotenv

from kestrel import data as data_tools
from kestrel import google_tools
from kestrel import tools as tools_module
from kestrel.agent import MAX_CONTEXT_TOKENS, Agent
from kestrel.answer_policy import image_allowlist_from_env
from kestrel.approval import ApprovalGate, TerminalApprover
from kestrel.bench import cli as bench_cli
from kestrel.demo import DEMO_NOTICE, DEMO_PROMPTS
from kestrel.distill import dataset as distill
from kestrel.llm import PROVIDERS, LLMError, build_llm
from kestrel.mcp_client import MCPManager, load_config
from kestrel.present import cli as present_cli
from kestrel.tools import registry
from kestrel.tracing import Tracer

DIM, YELLOW, RESET = "\033[2m", "\033[33m", "\033[0m"


WAKE_OFF_NOTICE = "Wake word off: 'Kestrel' isn't heard. Set KESTREL_WAKE=on (docs/voice-wake.md) to use it."


def dim(text: str) -> None:
    print(f"{DIM}{text}{RESET}")


def format_call(name: str, args_json: str) -> str:
    """get_current_time(timezone="Asia/Tokyo") style, for display."""
    try:
        args = json.loads(args_json or "{}")
        shown = ", ".join(f"{k}={json.dumps(v, ensure_ascii=False)}" for k, v in args.items())
    except json.JSONDecodeError, AttributeError:
        shown = args_json
    return f"{name}({shown})"


class TerminalEvents:
    """Shows agent events in the terminal: tool steps dimly, the answer streamed as it arrives."""

    def __init__(self, debug: bool = False):
        self.debug = debug
        self.open_line = False  # mid-way through printing streamed text
        self.streamed: dict[int, str] = {}  # step -> text streamed in that step
        self.args: dict[str, str] = {}  # call_id -> arguments, for the [tool] line

    def _end_line(self) -> None:
        if self.open_line:
            print()
            self.open_line = False

    def __call__(self, event: dict) -> None:
        kind = event["type"]
        if kind == "step_started" and event["step"] == 1:
            self.streamed.clear()
        elif kind == "text_delta":
            if not self.open_line:
                print("\nkestrel > ", end="")
                self.open_line = True
            print(event["text"], end="", flush=True)
            self.streamed[event["step"]] = self.streamed.get(event["step"], "") + event["text"]
        elif kind == "tool_call":
            self._end_line()  # text before a tool call was the model thinking aloud
            self.args[event["call_id"]] = event["arguments"]
        elif kind == "tool_result":
            args = self.args.get(event["call_id"], "{}")
            one_line = " ".join(event["result"].split())
            if len(one_line) > 100:
                one_line = one_line[:97] + "..."
            dim(f"[tool] {format_call(event['name'], args)} -> {one_line}")
            if self.debug:
                dim(f"[debug] call: {json.dumps({'name': event['name'], 'arguments': args})}")
                dim(f"[debug] result: {json.dumps(event['result'], ensure_ascii=False)}")
        elif kind == "answer":
            self._end_line()
            if event["text"] not in self.streamed.values():  # e.g. max_steps or error messages
                print(f"\nkestrel > {event['text']}")


def provider_chain(cli_provider: str | None) -> list[str]:
    """--provider pins one provider; otherwise KESTREL_PROVIDERS (e.g. "gemini,groq,ollama")."""
    if cli_provider:
        return [cli_provider]
    names = [n.strip().lower() for n in (os.getenv("KESTREL_PROVIDERS") or "gemini").split(",") if n.strip()]
    unknown = [n for n in names if n not in PROVIDERS]
    if unknown:
        sys.exit(f"KESTREL_PROVIDERS has unknown provider(s) {unknown}. Choose from: {', '.join(PROVIDERS)}")
    return names


def parse_feedback(text: str) -> tuple[str, str] | None:
    """'/good' or '/bad  too long' -> ("bad", "too long"); anything else -> None."""
    command, _, note = text.strip().partition(" ")
    if command.lower() in ("/good", "/bad"):
        return command[1:].lower(), note.strip()
    return None


def run_report(args: argparse.Namespace, tracer: Tracer) -> None:
    from kestrel import trace_report
    from kestrel.tools import registry

    with tracer.connect() as conn:
        if args.command == "traces":
            trace_report.print_traces(conn, args.n)
        elif args.command == "trace":
            try:
                trace_id = tracer.find_trace_id(args.id)
            except LookupError as e:
                sys.exit(str(e))
            trace_report.print_trace(conn, trace_id)
        elif args.command == "stats":
            trace_report.print_stats(conn)
        elif args.command == "export":
            out = Path(args.out)
            written, skipped = trace_report.export(conn, args.rated, out, registry.schemas())
            print(
                f"Wrote {written} trace(s) to {out}"
                + (f" ({skipped} skipped: no stored text, errored, or demo)" if skipped else "")
            )


def main() -> None:
    load_dotenv()  # reads your API keys from the .env file
    if isinstance(sys.stdout, io.TextIOWrapper):  # odd characters in files/web results can't crash printing
        sys.stdout.reconfigure(errors="replace")

    parser = argparse.ArgumentParser(prog="kestrel", description="Chat with Kestrel, or inspect its traces.")
    parser.add_argument(
        "--provider",
        choices=[*PROVIDERS, "routed"],  # routed: the Phase 4 router (kestrel/router.py), off by default
        help="use only this provider (default: the KESTREL_PROVIDERS chain from .env)",
    )
    parser.add_argument("--model", help="override the first provider's default model")
    parser.add_argument("--list-models", action="store_true", help="show available model IDs")
    parser.add_argument("--debug", action="store_true", help="print full JSON of each tool call and result")
    parser.add_argument("--no-mcp", action="store_true", help="don't start the MCP servers in kestrel.mcp.json")
    parser.add_argument(
        "--tools",
        dest="agent_tools",
        nargs="+",
        choices=["google", "data"],
        help="opt-in tool sets: google = Gmail and Calendar read (docs/google.md); data = read-only analysis of "
        "local datasets (docs/data.md); or KESTREL_TOOLS=google,data",
    )
    sub = parser.add_subparsers(
        dest="command", metavar="{app,chat,traces,trace,stats,export,web,telegram,bench,distill,present}"
    )
    p = sub.add_parser("app", help="the one app: the console with a Settings panel (what `kestrel` alone runs)")
    p.add_argument("--port", type=int, default=int(os.getenv("KESTREL_PORT", "8765")))
    p.add_argument("--no-open", action="store_true", help="print the link instead of opening the browser")
    sub.add_parser("chat", help="terminal chat (what `kestrel` with flags and no command runs)")
    p = sub.add_parser("traces", help="list recent traces")
    p.add_argument("-n", type=int, default=20, help="how many (default 20)")
    p = sub.add_parser("trace", help="show one trace as a tree")
    p.add_argument("id", help="trace id or its first few characters")
    sub.add_parser("stats", help="latency, tokens, cost, tools, error and fallback rates, ratings")
    p = sub.add_parser("web", help="open the web console (chat, approvals, traces, stats)")
    p.add_argument("--port", type=int, default=int(os.getenv("KESTREL_PORT", "8765")))
    p.add_argument("--build", action="store_true", help="build the frontend first (needs Node.js)")
    sub.add_parser("telegram", help="chat and approve from Telegram (long polling; needs the telegram extra)")
    p = sub.add_parser("export", help="export traces as chat-format JSONL")
    p.add_argument("--rated", choices=["good", "bad", "any"], default="good")
    p.add_argument("--out", default="data/traces.jsonl")
    bench_cli.add_parser(sub)
    distill.add_parser(sub)
    present_cli.add_parser(sub)
    bare = len(sys.argv) == 1  # `kestrel` alone opens the app; any flag keeps terminal chat (owner decision Q1)
    args = parser.parse_args()
    if bare or args.command == "app":  # the saved settings decide; .env's KESTREL_TOOLS and KESTREL_MCP don't
        run_app(args)
        return
    args.data = None
    if args.command not in ("bench", "distill", "present") and data_tools.requested(args.agent_tools):
        try:  # checked before any model is touched
            args.data = data_tools.load_settings(workspace=tools_module.WORKSPACE)
        except data_tools.DataConfigError as e:
            sys.exit(str(e))
    if os.getenv("KESTREL_MCP", "on").strip().lower() in ("off", "0", "false", "no"):
        args.no_mcp = True
    args.google = None
    if args.command not in ("bench", "distill", "present") and google_tools.requested(args.agent_tools):
        try:  # checked before any model or network is touched
            args.google = google_tools.load_settings(workspace=tools_module.WORKSPACE)
        except google_tools.GoogleConfigError as e:
            sys.exit(str(e))

    if args.command == "bench":
        sys.exit(bench_cli.main(args))
    if args.command == "distill":
        sys.exit(distill.main(args))
    if args.command == "present":  # its own six tools; MCP servers and --tools are never started
        sys.exit(present_cli.main(args))

    tracer = Tracer()
    if args.command == "web":
        run_web(args, tracer)
        return
    if args.command == "telegram":
        run_telegram(args)
        return
    if args.command and args.command != "chat":
        run_report(args, tracer)
        return

    try:
        llm, skipped = build_llm(
            provider_chain(args.provider),
            args.model,
            on_retry=lambda p, reason, wait: dim(f"[retry] {p} {reason}; waiting {wait:.1f}s"),
            on_fallback=lambda msg: print(f"{YELLOW}[fallback] {msg}{RESET}"),
        )
        for warning in skipped:
            dim(f"[skip] {warning}")
        if args.list_models:
            print("\n".join(llm.list_models()))
            return
    except LLMError as e:
        sys.exit(f"Kestrel can't start: {e}")

    mcp = None if args.no_mcp else start_mcp()
    google = start_google(args)
    data = start_data(args)
    try:
        chat(llm, tracer, args)
    finally:
        for manager in (mcp, google, data):
            if manager:
                manager.close()


def run_web(args: argparse.Namespace, tracer: Tracer) -> None:
    import uvicorn

    from kestrel.web import WebConfig, build_frontend, create_app

    if args.build:
        build_frontend()
    llm, problem = None, None
    try:
        llm, skipped = build_llm(
            provider_chain(args.provider),
            args.model,
            on_retry=lambda p, reason, wait: dim(f"[retry] {p} {reason}; waiting {wait:.1f}s"),
            on_fallback=lambda msg: print(f"{YELLOW}[fallback] {msg}{RESET}"),
        )
        for warning in skipped:
            dim(f"[skip] {warning}")
    except LLMError as e:
        problem = str(e)
        print(f"{YELLOW}Chat is disabled: {problem}. Traces and stats still work.{RESET}")
    mcp = None if args.no_mcp else start_mcp()
    google = start_google(args)
    data = start_data(args)

    def make_agent(on_event, approver):
        if llm is None:
            raise RuntimeError(problem)
        return Agent(
            llm,
            on_event=on_event,
            gate=ApprovalGate(approver),
            tracer=tracer,
            max_context_tokens=int(os.getenv("KESTREL_MAX_CONTEXT_TOKENS", MAX_CONTEXT_TOKENS)),
        )

    demo = llm is not None and any(l.provider.name == "demo" for l in llm.llms)
    info = {
        "demo": demo,
        "demo_notice": DEMO_NOTICE if demo else None,
        "demo_prompts": DEMO_PROMPTS if demo else [],
        "chat_available": llm is not None,
        "problem": problem,
        "models": [{"provider": l.provider.name, "model": l.model} for l in llm.llms] if llm else [],
        "tools": [{"name": t.name, "risk": t.risk, "server": t.server} for t in registry.tools.values()],
    }
    extra_hosts = tuple(h.strip() for h in os.getenv("KESTREL_ALLOWED_HOSTS", "").split(",") if h.strip())
    config = WebConfig(
        port=args.port,
        host=os.getenv("KESTREL_HOST", "127.0.0.1"),
        session_info=info,
        extra_hosts=extra_hosts,
        image_allowlist=image_allowlist_from_env(),
    )
    if token := os.getenv("KESTREL_TOKEN"):  # a fixed token, e.g. so a Docker container keeps the same link
        config.token = token
    from kestrel.wake import build_wake_service

    wake = build_wake_service(tracer.record_wake)  # None unless KESTREL_WAKE=on
    app = create_app(make_agent, tracer, config, wake=wake)
    print(f"Kestrel console: {config.url()}", flush=True)
    if wake is not None:
        dim(f"Wake word on: listening for 'Kestrel' (model {wake.settings.model_dir}). Audio stays in memory.")
    else:
        dim(WAKE_OFF_NOTICE)
    if demo:
        print(f"{YELLOW}{DEMO_NOTICE}{RESET}", flush=True)
    dim("Only this machine can connect; the token in the link is your key. Ctrl+C to stop.")
    try:
        uvicorn.run(app, host=config.host, port=args.port, log_level="warning")
    finally:
        for manager in (mcp, google, data):
            if manager:
                manager.close()


def run_app(args: argparse.Namespace) -> None:
    """`kestrel` alone: the console with its Settings panel, one profile at a time (docs/one-app-design.md)."""
    import threading
    import webbrowser

    import uvicorn

    from kestrel.app import settings as app_settings
    from kestrel.app.profile import ProfileError
    from kestrel.app.runtime import AppRuntime
    from kestrel.web import WebConfig, create_app

    try:
        saved = app_settings.load()
    except app_settings.SettingsError as e:
        sys.exit(str(e))
    tracer = Tracer()

    def wake_builder():
        from kestrel.wake import build_wake_service
        from kestrel.wake.service import WakeSettings

        model_dir = WakeSettings.from_env().model_dir
        if not model_dir.is_dir():
            raise ProfileError("Wake word: the model isn't installed (docs/voice-wake.md, step 2)")
        try:
            return build_wake_service(tracer.record_wake, enabled=True)
        except ImportError:
            raise ProfileError("Wake word needs its optional extra: uv sync --extra wake") from None

    runtime = AppRuntime(saved, wake_builder=wake_builder)

    def make_agent(on_event, approver):
        profile = runtime.profile
        if profile is None:
            raise RuntimeError(runtime.problem or "no model is set up")
        return Agent(
            profile.llm,
            tools=profile.registry,
            on_event=on_event,
            gate=ApprovalGate(approver),
            tracer=tracer,
            max_context_tokens=int(os.getenv("KESTREL_MAX_CONTEXT_TOKENS", MAX_CONTEXT_TOKENS)),
        )

    extra_hosts = tuple(h.strip() for h in os.getenv("KESTREL_ALLOWED_HOSTS", "").split(",") if h.strip())
    config = WebConfig(
        port=args.port if args.command == "app" else int(os.getenv("KESTREL_PORT", "8765")),
        host=os.getenv("KESTREL_HOST", "127.0.0.1"),
        session_info={"demo_notice": DEMO_NOTICE, "demo_prompts": DEMO_PROMPTS},
        extra_hosts=extra_hosts,
        image_allowlist=image_allowlist_from_env(),
    )
    if token := os.getenv("KESTREL_TOKEN"):
        config.token = token
    app = create_app(make_agent, tracer, config, runtime=runtime)
    print(f"Kestrel: {config.url()}", flush=True)
    dim(f"Settings: {app_settings.SETTINGS_FILE} (model {saved.model}; tools {', '.join(saved.tools) or 'none'}).")
    dim("Only this machine can connect; the token in the link is your key. Ctrl+C to stop.")
    if not getattr(args, "no_open", False):
        threading.Timer(1.5, webbrowser.open, args=(config.url(),)).start()  # once the server is listening
    uvicorn.run(app, host=config.host, port=config.port, log_level="warning")


def run_telegram(args: argparse.Namespace) -> None:
    """`kestrel telegram`: the two .env lines are checked before any model or network is touched."""
    try:
        from kestrel.notify.settings import NotifyConfigError, load_notify_settings
        from kestrel.telegram import bot as telegram_bot
        from kestrel.telegram.settings import TelegramConfigError, load_settings
    except ImportError:
        sys.exit("The Telegram channel needs its optional extra: uv sync --extra telegram")
    try:
        load_settings()
        load_notify_settings()  # KESTREL_NOTIFY=on: checked here too, before any model or network
    except (TelegramConfigError, NotifyConfigError) as e:
        sys.exit(str(e))
    try:
        llm, skipped = build_llm(
            provider_chain(args.provider),
            args.model,
            on_retry=lambda p, reason, wait: dim(f"[retry] {p} {reason}; waiting {wait:.1f}s"),
            on_fallback=lambda msg: print(f"{YELLOW}[fallback] {msg}{RESET}"),
        )
    except LLMError as e:
        sys.exit(f"Kestrel can't start: {e}")
    for warning in skipped:
        dim(f"[skip] {warning}")
    mcp = None if args.no_mcp else start_mcp()
    google = start_google(args)
    data = start_data(args)
    try:
        telegram_bot.run(llm, max_context_tokens=int(os.getenv("KESTREL_MAX_CONTEXT_TOKENS", MAX_CONTEXT_TOKENS)))
    except telegram_bot.AlreadyRunning as e:
        sys.exit(str(e))
    finally:
        for manager in (mcp, google, data):
            if manager:
                manager.close()


def start_google(args: argparse.Namespace) -> MCPManager | None:
    """The opt-in Google tools (`--tools google`), or None. Settings were checked in main()."""
    settings = getattr(args, "google", None)
    if settings is None:
        return None
    dim(f"[google] starting {google_tools.PIN} (read only; every call asks)...")

    def problem(server: str, message: str) -> None:
        print(f"{YELLOW}[google] {google_tools.mask(message, settings.address)}{RESET}")

    manager = google_tools.start(settings, registry, problem)
    added = [t.name for t in registry.tools.values() if t.server == google_tools.SERVER]
    dim("[google] " + (", ".join(added) or "no tools registered"))
    return manager


def start_data(args: argparse.Namespace) -> MCPManager | None:
    """The opt-in data tools (`--tools data`), or None. Settings were checked in main()."""
    settings = getattr(args, "data", None)
    if settings is None:
        return None
    dim(f"[data] starting kestrel-data over {settings.folder} (read only)...")

    def problem(server: str, message: str) -> None:
        print(f"{YELLOW}[data] {message}{RESET}")

    manager: MCPManager = data_tools.start(settings, registry, problem)
    added = [t.name for t in registry.tools.values() if t.server == data_tools.SERVER]
    dim("[data] " + (", ".join(added) or "no tools registered"))
    return manager


def start_mcp() -> MCPManager | None:
    """Connect to the servers in kestrel.mcp.json and add their tools. Never fatal."""
    try:
        config = load_config()
    except ValueError as e:
        print(f"{YELLOW}[mcp] {e}; continuing without MCP{RESET}")
        return None
    if not config or not config.servers:
        return None
    dim(f"[mcp] starting {', '.join(s.name for s in config.servers)}...")
    manager = MCPManager.from_config(
        config, on_problem=lambda server, msg: print(f"{YELLOW}[mcp] {server} {msg}{RESET}")
    )
    manager.start()
    added = manager.register_tools(registry, config.safe_tools, config.capabilities)
    for name in sorted(set(config.declared()) - {t.name for t in added}):
        print(f"{YELLOW}[mcp] the config narrows '{name}', but no connected server has that tool{RESET}")
    if added:
        dim("[mcp] " + ", ".join(f"{t.name} ({t.risk})" for t in added))
    return manager


def chat(llm, tracer: Tracer, args: argparse.Namespace) -> None:
    agent = Agent(
        llm,
        on_event=TerminalEvents(args.debug),
        max_context_tokens=int(os.getenv("KESTREL_MAX_CONTEXT_TOKENS", MAX_CONTEXT_TOKENS)),
        gate=ApprovalGate(TerminalApprover()),
        tracer=tracer,
    )
    chain = " -> ".join(f"{l.provider.name} / {l.model}" for l in llm.llms)
    print(f"Kestrel is listening ({chain}). Type 'exit' to quit; rate answers with /good or /bad [note].")
    if any(l.provider.name == "demo" for l in llm.llms):
        print(f"{YELLOW}{DEMO_NOTICE} Try: {DEMO_PROMPTS[3]!r}{RESET}")
    if not tracer.record_content:
        dim("[trace] KESTREL_TRACE_CONTENT=off: recording timings and token counts only")
    last_trace: str | None = None

    while True:
        try:
            user_text = input("\nyou > ").strip()
        except EOFError, KeyboardInterrupt:  # input ran out, Ctrl+Z, or Ctrl+C
            break
        if user_text.lower() in {"exit", "quit"}:
            break
        if not user_text:
            continue
        if user_text.startswith("/"):
            feedback = parse_feedback(user_text)
            if feedback is None:
                print("Commands: /good [note], /bad [note], exit")
            elif last_trace is None:
                print("Nothing to rate yet.")
            else:
                tracer.rate(last_trace, *feedback)
                dim(f"[trace {last_trace[:8]} rated {feedback[0]}]")
            continue

        checkpoint = len(agent.messages)
        try:
            result = agent.run(user_text)
        except KeyboardInterrupt:  # Ctrl+C mid-turn: drop the half-finished turn, keep chatting
            del agent.messages[checkpoint:]
            dim("\n[interrupted]")
            continue
        last_trace = result.trace_id
        details = [
            f"trace {(result.trace_id or '?')[:8]}",
            f"{result.steps} step(s)",
            f"{result.tokens:,} tokens",
            f"{(result.duration_ms or 0) / 1000:.1f}s",
        ]
        primary = llm.provider.name
        if result.stop_reason != "answered":
            details.insert(1, result.stop_reason)
        if result.providers not in ([], [primary]):
            details.append(f"answered by {', '.join(result.providers)}")
        dim(f"[{' | '.join(details)}]")
