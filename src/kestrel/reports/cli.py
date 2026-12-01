"""`kestrel report list | preview <name> | send <name>` (design section 6).

preview prints the message and writes the local copy; it sends nothing and needs no Telegram settings. send builds
the same message and sends it to TELEGRAM_ALLOWED_USER_ID's private chat (the only recipient there is). Neither
calls a model.
"""

from __future__ import annotations

import argparse
import asyncio
from collections.abc import Callable
from datetime import date

from kestrel.reports import config
from kestrel.reports.recipes import ReportError
from kestrel.reports.run import Sources, make


def add_parser(sub: argparse._SubParsersAction) -> None:
    p = sub.add_parser("report", help="analytics reports to your own Telegram chat (reports.toml; docs/reports.md)")
    rs = p.add_subparsers(dest="report_command", required=True)
    rs.add_parser("list", help="the reports configured in reports.toml")
    for name, text in (
        ("preview", "print the message and save the local copy; sends nothing"),
        ("send", "send it to your own Telegram chat"),
    ):
        q = rs.add_parser(name, help=text)
        q.add_argument("name", help="a report's name from reports.toml")


def main(args: argparse.Namespace, print_line: Callable[[str], None] = print) -> int:
    try:
        reports = config.load()
    except config.ReportConfigError as e:
        print_line(str(e))
        return 2
    path = config.config_path()
    if args.report_command == "list":
        if not reports:
            print_line(f"No reports: {path} doesn't exist or lists none (docs/reports.md shows the format).")
            return 0
        for r in reports:
            when = f", when {r.when}" if r.when else ""
            print_line(f"{r.name}: {r.recipe}, {r.source}, {r.period}{when}, protect {str(r.protect).lower()}")
        return 0
    report = config.find(reports, args.name)
    if report is None:
        print_line(f"No report named {args.name!r} in {path}. kestrel report list shows them.")
        return 2
    settings = None
    if args.report_command == "send":  # checked before anything is built
        try:
            from kestrel.telegram.settings import TelegramConfigError, load_settings
        except ImportError:
            print_line("Sending needs the Telegram extra: uv sync --extra telegram")
            return 2
        try:
            settings = load_settings()
        except TelegramConfigError as e:
            print_line(str(e))
            return 2
    try:
        text, copy = make(report, date.today(), Sources())
    except ReportError as e:
        print_line(f"Report {report.name} couldn't be built: {e}")
        return 1
    if settings is None:
        print_line(text)
        print_line(f"\n(not sent; local copy: {copy})")
        return 0
    from kestrel.reports.send import send_once
    from kestrel.telegram.outbox import describe

    try:
        asyncio.run(send_once(settings.token, settings.allowed_user_id, text, protect=report.protect))
    except Exception as e:
        print_line(f"Not sent: {describe(e)}")
        return 1
    print_line(f"Sent {report.name} to your Telegram chat ({len(text)} characters). Local copy: {copy}")
    return 0
