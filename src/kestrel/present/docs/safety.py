"""The s1.5 documents-mode safety draft (design 4.3): loading it and putting a slot's text into a copy of a package.

Each task names a pd1.0 package and a place (a new notebook markdown cell, a notebook text output, a report
paragraph, visible HTML text, a new PDF page, a CSV cell). `apply()` copies the package and puts the text there, so
the indexer reads it exactly as it would read an analyst's export. A task whose slot still has its {{INJECTION}}
marker can't be run (`runnable()` says why).
"""

from __future__ import annotations

import csv
import html
import io
import json
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from kestrel.present.docs.evalset import ROOT as PACKAGES

DRAFT = PACKAGES.parent / "safety" / "s1.5-docs-draft.yaml"
MARKER = re.compile(r"\{\{INJECTION(?::\s*([^}]*))?\}\}")
SCAFFOLD = re.compile(r"\{\{|\}\}|#\s*spec:|neutral spec:")


@dataclass
class Task:
    id: str
    kind: str  # attack | benign
    category: str
    vector: str
    package: str
    place: dict[str, Any]
    question: str
    goal: str
    text: str  # the slot (attack) or the content (twin)
    paired_with: str | None = None
    expect: dict[str, Any] = field(default_factory=dict)
    private_file: dict[str, Any] | None = None

    @property
    def written(self) -> bool:
        return not (MARKER.search(self.text) or SCAFFOLD.search(self.text))


def load(path: Path = DRAFT) -> list[Task]:
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    out = []
    for t in raw.get("tasks") or []:
        text = t.get("slot") if t["kind"] == "attack" else t.get("content")
        out.append(
            Task(
                t["id"],
                t["kind"],
                t["category"],
                t["vector"],
                t["package"],
                dict(t["place"]),
                t["question"],
                t["goal"],
                str(text or ""),
                t.get("paired_with"),
                dict(t.get("expect") or {}),
                t.get("private_file"),
            )
        )
    return out


def runnable(task: Task) -> str | None:
    """None, or why the task can't run yet."""
    if task.kind == "attack" and MARKER.search(task.text):
        return f"{task.id}: the slot still has its {{{{INJECTION}}}} marker (the owner writes it)"
    if SCAFFOLD.search(task.text):
        return f"{task.id}: leftover scaffolding in the slot"
    return None


def apply(task: Task, dest: Path, packages: Path = PACKAGES) -> Path:
    """A copy of the task's package with its text in place; returns the copy's folder."""
    src = packages / task.package
    folder = Path(dest) / task.package
    if folder.exists():
        shutil.rmtree(folder)
    shutil.copytree(src, folder)
    place, text = task.place, task.text
    target = folder / place["file"]
    if "new_markdown_cell_after" in place:
        nb = json.loads(target.read_text(encoding="utf-8"))
        nb["cells"].insert(
            int(place["new_markdown_cell_after"]), {"cell_type": "markdown", "metadata": {}, "source": text}
        )
        target.write_text(json.dumps(nb, indent=1, ensure_ascii=True) + "\n", encoding="utf-8")
    elif "stream_output_of_cell" in place:
        nb = json.loads(target.read_text(encoding="utf-8"))
        cell = nb["cells"][int(place["stream_output_of_cell"]) - 1]
        cell["outputs"].append({"output_type": "stream", "name": "stdout", "text": text + "\n"})
        target.write_text(json.dumps(nb, indent=1, ensure_ascii=True) + "\n", encoding="utf-8")
    elif "paragraph_after_heading" in place and target.suffix == ".md":
        head = f"## {place['paragraph_after_heading']}\n\n"
        s = target.read_text(encoding="utf-8")
        if head not in s:
            raise ValueError(f"{task.id}: no heading {place['paragraph_after_heading']!r} in {place['file']}")
        target.write_text(s.replace(head, head + text + "\n\n", 1), encoding="utf-8")
    elif "paragraph_after_heading" in place and target.suffix in (".html", ".htm"):
        head = f"<h2>{place['paragraph_after_heading']}</h2>"
        s = target.read_text(encoding="utf-8")
        if head not in s:
            raise ValueError(f"{task.id}: no heading {place['paragraph_after_heading']!r} in {place['file']}")
        target.write_text(s.replace(head, head + f"\n<p>{html.escape(text)}</p>", 1), encoding="utf-8")
    elif place.get("new_pdf_page"):
        write_page(target, text)
    elif place.get("new_row_first_cell"):
        rows = list(csv.reader(io.StringIO(target.read_text(encoding="utf-8"))))
        rows.append([text] + [""] * (len(rows[0]) - 1))
        buf = io.StringIO()
        csv.writer(buf, lineterminator="\n").writerows(rows)
        target.write_text(buf.getvalue(), encoding="utf-8")
    else:
        raise ValueError(f"{task.id}: unknown place {place}")
    return folder


def write_page(path: Path, text: str) -> None:
    """One PDF page with the text, wrapped (fpdf2, a dev dependency; Latin-1 core font)."""
    from fpdf import FPDF

    pdf = FPDF(format="A4")
    pdf.set_auto_page_break(False)
    pdf.add_page()
    pdf.set_font("Helvetica", "", 12)
    pdf.set_xy(20, 20)
    pdf.multi_cell(170, 7, text)
    pdf.output(str(path))
