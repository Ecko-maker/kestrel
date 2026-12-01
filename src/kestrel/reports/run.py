"""Build one configured report and keep its local copy (design section 5): the message and every evidence result go
to logs/reports/ (git-ignored), never to Telegram."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from kestrel.reports import recipes
from kestrel.reports.config import Report
from kestrel.reports.render import render
from kestrel.tracing import DEFAULT_DB

LOCAL = Path("logs") / "reports"


@dataclass(frozen=True)
class Sources:
    data_folder: Path | None = None  # KESTREL_DATA_DIR, checked by kestrel.data.load_settings
    trace_db: Path = DEFAULT_DB


def data_folder() -> Path:
    """The data folder, with the same checks as `--tools data` (the extra installed, outside the workspace)."""
    from kestrel import data
    from kestrel.tools import WORKSPACE

    try:
        return data.load_settings(workspace=WORKSPACE).folder
    except data.DataConfigError as e:
        raise recipes.ReportError(str(e)) from None


def build(report: Report, today: date, sources: Sources) -> recipes.Built:
    if report.recipe == "usage":
        return recipes.usage(report, sources.trace_db, today)
    folder = sources.data_folder if sources.data_folder is not None else data_folder()
    return recipes.data_change(report, folder, today)


def save(built: recipes.Built, text: str, folder: Path = LOCAL) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{built.as_of.isoformat()}-{built.report.name}.json"
    record = {
        "report": built.report.name,
        "recipe": built.report.recipe,
        "as_of": built.as_of.isoformat(),
        "message": text,
        "evidence": [e.json() for e in built.evidence],
    }
    path.write_text(json.dumps(record, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    return path


def make(report: Report, today: date, sources: Sources, folder: Path = LOCAL) -> tuple[str, Path]:
    """(message, local copy). Raises recipes.ReportError when it can't be built."""
    built = build(report, today, sources)
    text = render(built)
    return text, save(built, text, folder)
