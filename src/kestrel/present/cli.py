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
    p = sub.add_parser("present", help="presentation copilot: cue sheet from a dataset + brief, live cue cards")
    ps = p.add_subparsers(dest="present_command", required=True)
    a = ps.add_parser("prep", help="dataset + brief -> cue sheet (presentations/<name>/)")
    a.add_argument("--dataset", required=True, help="the dataset's name in KESTREL_DATA_DIR (never a path)")
    a.add_argument("--brief", required=True, type=Path, help="the brief: Markdown with a YAML header")
    a.add_argument("--name", help="the sheet's name (default: the brief's folder name)")
    a.add_argument("--out", type=Path, default=Path(DEFAULT_OUT), help=f"where sheets go (default {DEFAULT_OUT}/)")
    b = ps.add_parser("live", help="type questions, get private cue cards in this console")
    b.add_argument("--sheet", required=True, type=Path, help="the sheet's folder, e.g. presentations/q1")
    c = ps.add_parser("clear", help="delete a sheet's parking lot and summary (the sheet stays)")
    c.add_argument("--sheet", required=True, type=Path)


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
    if note := notice_ignored(args):
        print(note)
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

        console(open_session(args.sheet, llm, provider, model, settings.folder))
        return 0
    except PresentError as e:
        print(e, file=sys.stderr)
        return 2
    except ValueError as e:  # the brief's own errors (BriefError) and the data tools' refusals
        print(e, file=sys.stderr)
        return 2
