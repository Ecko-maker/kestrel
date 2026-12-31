"""`kestrel present prep | live | clear` (docs/presentation-copilot-design.md). Nothing heavy is imported until a
`present` command runs: the default agent never sees any of it."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Any

DEFAULT_OUT = "presentations"


def add_parser(sub: Any) -> None:
    p = sub.add_parser(
        "present", help="presentation copilot: cue sheet from a dataset + brief or your own documents, live cue cards"
    )
    ps = p.add_subparsers(dest="present_command", required=True)
    a = ps.add_parser("prep", help="dataset + brief -> cue sheet (presentations/<name>/)")
    a.add_argument("--dataset", help="the dataset's name in KESTREL_DATA_DIR (never a path)")
    a.add_argument(
        "--brief", type=Path, help="the brief: Markdown with a YAML header (with --docs: any Markdown, optional)"
    )
    a.add_argument("--docs", metavar="NAME", help="documents mode: prepare from an index made by `present add`")
    a.add_argument("--name", help="the sheet's name (default: the brief's folder name)")
    a.add_argument("--out", type=Path, default=Path(DEFAULT_OUT), help=f"where sheets go (default {DEFAULT_OUT}/)")
    b = ps.add_parser("live", help="type questions, get private cue cards in this console")
    b.add_argument("--sheet", type=Path, help="the sheet's folder, e.g. presentations/q1")
    b.add_argument("--docs", metavar="NAME", help="documents mode: answer from an index made by `present add`")
    b.add_argument(
        "--listen",
        action="store_true",
        help="stage 3: listen to the room's questions (local speech-to-text; the microphone starts OFF: F9)",
    )
    b.add_argument(
        "--keep-transcript",
        action="store_true",
        help="with --listen: also write what was heard to the sheet's transcript.txt (deleted by `present clear`)",
    )
    b.add_argument("--speak", action="store_true", help="stage 4: `s` reads the newest card aloud, only on your tap")
    b.add_argument(
        "--detect",
        choices=("model", "rules"),
        default="model",
        help="question detection: rules + the local model for unclear speech (default), or rules alone",
    )
    c = ps.add_parser("clear", help="delete a sheet's parking lot, summary and kept transcript (the sheet stays)")
    c.add_argument("--sheet", required=True, type=Path)
    e = ps.add_parser("listen-eval", help="E5: question detection on the l1.0 set (this computer only, no Groq)")
    e.add_argument("--detect", choices=("model", "rules"), default="model", help="rules + local model, or rules alone")
    e.add_argument("--audio", action="store_true", help="also the 120-segment audio subset (Windows voices, whisper)")
    e.add_argument("--stt", default="base.en-q5_1", help="speech model for --audio (base.en-q5_1, small.en-q5_1)")
    e.add_argument("--out", type=Path, help="also write the report here (Markdown)")
    from kestrel.present.docs.cli import add_parsers

    add_parsers(ps)


def notice_ignored(args: argparse.Namespace, env: Any = os.environ) -> str | None:
    """--tools, KESTREL_TOOLS and kestrel.mcp.json don't apply in this mode (design 5.1)."""
    if getattr(args, "agent_tools", None) or env.get("KESTREL_TOOLS", "").strip():
        return "Presentation mode uses its own six read-only tools: --tools, KESTREL_TOOLS and MCP servers are ignored."
    return None


def main(args: argparse.Namespace) -> int:
    from kestrel import data as data_opt
    from kestrel import tools as tools_module
    from kestrel.present import PresentError

    if args.present_command == "clear":
        from kestrel.present.live import clear

        removed = clear(args.sheet)
        print(f"Removed {', '.join(removed)}." if removed else "Nothing to remove.")
        return 0
    if args.present_command == "listen-eval":
        return listen_eval_main(args)
    if args.present_command in ("add", "list", "show", "remove") or getattr(args, "docs", None):
        return docs_main(args)
    if note := notice_ignored(args):
        print(note)
    if args.present_command == "live" and getattr(args, "keep_transcript", False) and not args.listen:
        print("--keep-transcript works only with --listen.", file=sys.stderr)
        return 2
    if args.present_command == "live" and getattr(args, "listen", False):
        from kestrel.present.listen import wake_is_on
        from kestrel.wake.miclock import MicLock

        if wake_is_on():
            print(
                "Listening can't start with KESTREL_WAKE=on: the wake word would share the microphone. Unset it "
                "for this window.",
                file=sys.stderr,
            )
            return 2
        if (held := MicLock().holder()) is not None:
            print(f"Listening can't start: the microphone is in use by {held[1]} (process {held[0]}).", file=sys.stderr)
            return 2
    if args.present_command == "prep" and not (getattr(args, "dataset", None) and getattr(args, "brief", None)):
        print("present prep needs --dataset and --brief (or --docs NAME for documents mode).", file=sys.stderr)
        return 2
    if args.present_command == "live" and not getattr(args, "sheet", None):
        print("present live needs --sheet (or --docs NAME for documents mode).", file=sys.stderr)
        return 2
    try:
        settings = data_opt.load_settings(workspace=tools_module.WORKSPACE)
    except data_opt.DataConfigError as e:
        print(e, file=sys.stderr)
        return 2

    from kestrel import provider_chain
    from kestrel.llm import LLMError, build_llm

    chain = provider_chain(args.provider)
    if "routed" in chain:  # question 13: the six tools aren't in the student's lineage; teacher only
        print("Presentation mode doesn't use the router: pick a provider (e.g. --provider groq).", file=sys.stderr)
        return 2
    try:
        llm, _ = build_llm(chain, args.model)
    except LLMError as e:
        print(f"Kestrel can't start: {e}", file=sys.stderr)
        return 2
    provider, model = chain[0], str(getattr(llm, "model", None) or args.model or "?")
    try:
        if args.present_command == "prep":
            from kestrel.present.prep import prep

            folder = prep(
                llm,
                provider,
                model,
                settings.folder,
                args.dataset,
                args.brief,
                args.out,
                args.name,
                workspace=tools_module.WORKSPACE,
            )
            print(f"Cue sheet: {folder / 'sheet.md'}")
            return 0
        from kestrel.present.live import console, open_session

        session = open_session(args.sheet, llm, provider, model, settings.folder)
        if not (getattr(args, "listen", False) or getattr(args, "speak", False)):
            console(session)
            return 0
        return listen_main(args, session)
    except PresentError as e:
        print(e, file=sys.stderr)
        return 2
    except ValueError as e:  # the brief's own errors (BriefError) and the data tools' refusals
        print(e, file=sys.stderr)
        return 2


def docs_main(args: argparse.Namespace) -> int:
    """Documents mode (docs/presentation-rag-design.md): imported only for these commands."""
    from kestrel.present.docs import DocsError
    from kestrel.present.docs import cli as docs_cli

    try:
        if args.present_command == "add":
            return docs_cli.add(args)
        if args.present_command == "list":
            return docs_cli.list_indexes(args)
        if args.present_command == "show":
            return docs_cli.show(args)
        if args.present_command == "remove":
            return docs_cli.remove(args)
        if args.present_command == "prep" and getattr(args, "dataset", None):
            print("--docs and --dataset don't go together: documents mode reads only the index.", file=sys.stderr)
            return 2
        if args.present_command == "live" and any(getattr(args, k, None) for k in ("sheet", "listen", "speak")):
            print("--docs works without --sheet, --listen or --speak (typed questions only, for now).", file=sys.stderr)
            return 2
        if note := notice_ignored(args):
            print(note.replace("its own six read-only tools", "its own three read-only document tools"))
        from kestrel import provider_chain
        from kestrel.llm import LLMError, build_llm

        chain = provider_chain(args.provider)
        if "routed" in chain:
            print(
                "Presentation mode doesn't use the router: pick a provider (e.g. --provider ollama).", file=sys.stderr
            )
            return 2
        try:
            llm, _ = build_llm(chain, args.model)
        except LLMError as e:
            print(f"Kestrel can't start: {e}", file=sys.stderr)
            return 2
        provider, model = chain[0], str(getattr(llm, "model", None) or args.model or "?")
        return docs_cli.run(args, llm, provider, model)
    except DocsError as e:
        print(e, file=sys.stderr)
        return 2


def listen_eval_main(args: argparse.Namespace) -> int:
    """E5 (design 8.7.1): rules and the local model only, so no provider and no Groq."""
    from kestrel.present import detect, listen_eval
    from kestrel.wake.transcribe import TALK_MODELS

    if args.stt not in TALK_MODELS:
        print(f"--stt must be one of {', '.join(TALK_MODELS)}", file=sys.stderr)
        return 2
    judge = None
    if args.detect == "model":
        try:
            judge = detect.build_local_judge()
        except detect.DetectError as e:
            print(e, file=sys.stderr)
            return 2
    return listen_eval.main(judge, judge.name if judge else None, args.audio, args.stt, args.out)


def listen_main(args: argparse.Namespace, session: Any) -> int:
    """Stages 3-4 (design 8.2-8.6): imported only with --listen or --speak."""
    from kestrel.present import PresentError, listen_fingerprint
    from kestrel.present.listen_console import ListenConsole
    from kestrel.present.speak import CardSpeaker

    listener = None
    voice = None
    speaker = None
    if args.speak:
        from kestrel.present.speak import default_voice_name
        from kestrel.wake.speech import default_speaker

        speaker = CardSpeaker(default_speaker())
        voice = default_voice_name()
    if args.listen:
        from kestrel.present import detect
        from kestrel.present.listen import Listener, max_minutes
        from kestrel.wake.audio import MicSource
        from kestrel.wake.miclock import MicLock
        from kestrel.wake.transcribe import DEFAULT_TALK_MODEL, WhisperCppTranscriber, talk_model_file

        try:
            minutes = max_minutes()
            judge = None
            digest = None
            if args.detect == "model":
                judge = detect.build_local_judge()
                digest = detect.local_digest(judge.name)
        except (PresentError, detect.DetectError) as e:
            print(e, file=sys.stderr)
            return 2
        model_file = talk_model_file(DEFAULT_TALK_MODEL)
        if not model_file.is_file():
            print(f"No speech model at {model_file}: run scripts/get_talk_model.py once.", file=sys.stderr)
            return 2
        transcriber = WhisperCppTranscriber(model_file, prompt=None)  # no vocabulary hint for a room
        listener = Listener(
            session,
            MicSource,
            transcriber,
            judge,
            MicLock(),
            print,
            keep_transcript=args.keep_transcript,
            max_s=minutes * 60.0,
        )
        fp = listen_fingerprint(DEFAULT_TALK_MODEL, judge.name if judge else None, digest, voice)
        print(f"Listen mode {fp['sha']} (speech {DEFAULT_TALK_MODEL}, detection {args.detect}, {minutes} min max).")
    ListenConsole(session, listener, speaker).run()
    return 0
