"""Reading exported files into blocks (design 1.1): prose, code and tables, each with its locator and heading path.

Standard library for notebooks, HTML, CSV, Markdown and text; pypdf for PDFs (text layer only, no OCR); DuckDB for
Parquet (the `data` extra). A reader never runs anything from a file and never follows a link in it.
"""

from __future__ import annotations

import csv
import io
import json
import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path

SUPPORTED = (".ipynb", ".html", ".htm", ".csv", ".parquet", ".pdf", ".md", ".markdown", ".txt")
EXPORT_HINT = "export as PDF or CSV"


@dataclass
class Table:
    name: str
    columns: list[str]
    rows: list[list[str]]


@dataclass
class Block:
    kind: str  # prose | code | table
    locator: str  # "cell 14, output", "page 3", "slide 2", "table 1"
    heading: list[str] = field(default_factory=list)
    text: str = ""
    table: Table | None = None


@dataclass
class Read:
    blocks: list[Block] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)  # skipped parts (images, scanned pages, hidden HTML), counted


class Unsupported(Exception):
    """The whole file is skipped; the message is the reason `show` lists."""


def read(path: Path, rel: str) -> Read:
    suffix = path.suffix.lower()
    if suffix == ".ipynb":
        return read_notebook(path.read_text(encoding="utf-8", errors="replace"))
    if suffix in (".html", ".htm"):
        return read_html(path.read_text(encoding="utf-8", errors="replace"))
    if suffix == ".csv":
        return read_csv(path.read_text(encoding="utf-8-sig", errors="replace"), Path(rel).stem)
    if suffix == ".parquet":
        return read_parquet(path, Path(rel).stem)
    if suffix == ".pdf":
        return read_pdf(path, rel)
    if suffix in (".md", ".markdown", ".txt"):
        return read_markdown(path.read_text(encoding="utf-8", errors="replace"))
    if suffix == ".dbc":
        raise Unsupported("a Databricks archive (.dbc): export the notebooks one by one as .ipynb")
    raise Unsupported(f"{suffix or 'no extension'} isn't read: {EXPORT_HINT}")


# --- Markdown and text ----------------------------------------------------------------------------------------

_HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
_PIPE_ROW = re.compile(r"^\s*\|.*\|\s*$")
_PIPE_RULE = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$")


def _cells(line: str) -> list[str]:
    return [c.strip() for c in line.strip().strip("|").split("|")]


def markdown_blocks(text: str, heading: list[str], locator: str, kind: str = "prose") -> tuple[list[Block], list[str]]:
    """Split Markdown at headings; pipe tables become tables. Returns the blocks and the heading path at the end."""
    blocks: list[Block] = []
    path = list(heading)
    buf: list[str] = []
    lines = text.splitlines()
    n_tables = 0

    def flush() -> None:
        body = "\n".join(buf).strip()
        if body:
            blocks.append(Block(kind, locator, list(path), body))
        buf.clear()

    i = 0
    while i < len(lines):
        line = lines[i]
        m = _HEADING.match(line)
        if m:
            flush()
            level = len(m.group(1))
            path = [*path[: level - 1], m.group(2).strip()]
            i += 1
            continue
        if _PIPE_ROW.match(line) and i + 1 < len(lines) and _PIPE_RULE.match(lines[i + 1]):
            flush()
            header = _cells(line)
            rows = []
            i += 2
            while i < len(lines) and _PIPE_ROW.match(lines[i]):
                rows.append(_cells(lines[i]))
                i += 1
            n_tables += 1
            name = path[-1] if path else f"table {n_tables}"
            blocks.append(Block("table", f"{locator}table {n_tables}", list(path), table=Table(name, header, rows)))
            continue
        buf.append(line)
        i += 1
    flush()
    return blocks, path


def read_markdown(text: str) -> Read:
    blocks, _ = markdown_blocks(text, [], "")
    for b in blocks:
        if not b.locator:
            b.locator = "section" if b.heading else "text"
    return Read(blocks)


# --- HTML -----------------------------------------------------------------------------------------------------

_VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
_DROP = {"script", "style", "template", "noscript", "head", "svg"}
_BLOCK = {"p", "div", "li", "section", "article", "br", "tr", "blockquote", "pre", "dd", "dt", "figcaption", "td"}
_HIDDEN_STYLE = re.compile(r"display\s*:\s*none|visibility\s*:\s*hidden", re.I)


class _Html(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.stack: list[tuple[str, bool]] = []  # (tag, hides its content)
        self.hidden = 0
        self.dropped = {"comments": 0, "hidden elements": 0, "scripts and styles": 0}
        self.path: list[str] = []
        self.blocks: list[Block] = []
        self.buf: list[str] = []
        self.heading_level = 0
        self.heading_buf: list[str] = []
        self.table: list[list[str]] | None = None
        self.row: list[str] | None = None
        self.cell: list[str] | None = None
        self.n_tables = 0
        self.images = 0

    def _flush(self) -> None:
        text = re.sub(r"[ \t]+", " ", "".join(self.buf))
        text = "\n".join(line.strip() for line in text.splitlines() if line.strip())
        if text:
            self.blocks.append(Block("prose", "section" if self.path else "text", list(self.path), text))
        self.buf.clear()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = dict(attrs)
        hides = tag in _DROP or "hidden" in a or bool(_HIDDEN_STYLE.search(a.get("style") or ""))
        hides = hides or (a.get("aria-hidden") == "true")
        if tag not in _VOID:
            self.stack.append((tag, hides))
            if hides:
                if self.hidden == 0:
                    self.dropped["scripts and styles" if tag in _DROP else "hidden elements"] += 1
                self.hidden += 1
        if self.hidden:
            return
        if tag == "img":
            self.images += 1
        if re.fullmatch(r"h[1-6]", tag):
            self._flush()
            self.heading_level = int(tag[1])
            self.heading_buf = []
        elif tag == "table":
            self._flush()
            self.table = []
        elif tag == "tr" and self.table is not None:
            self.row = []
        elif tag in ("td", "th") and self.row is not None:
            self.cell = []
        elif tag in _BLOCK and self.table is None:
            self.buf.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in _VOID:
            return
        # pop to the matching tag (tolerates unclosed children)
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] == tag:
                for _, hides in self.stack[i:]:
                    if hides:
                        self.hidden -= 1
                del self.stack[i:]
                break
        if self.hidden:
            return
        if re.fullmatch(r"h[1-6]", tag) and self.heading_level:
            title = " ".join("".join(self.heading_buf).split())
            if title:
                self.path = [*self.path[: self.heading_level - 1], title]
            self.heading_level = 0
        elif tag in ("td", "th") and self.cell is not None and self.row is not None:
            self.row.append(" ".join("".join(self.cell).split()))
            self.cell = None
        elif tag == "tr" and self.row is not None and self.table is not None:
            if self.row:
                self.table.append(self.row)
            self.row = None
        elif tag == "table" and self.table is not None:
            rows, self.table = self.table, None
            if rows:
                self.n_tables += 1
                name = self.path[-1] if self.path else f"table {self.n_tables}"
                width = max(len(r) for r in rows)
                body = [r + [""] * (width - len(r)) for r in rows[1:]]
                header = rows[0] + [""] * (width - len(rows[0]))
                self.blocks.append(
                    Block("table", f"table {self.n_tables}", list(self.path), table=Table(name, header, body))
                )
        elif tag in _BLOCK and self.table is None:
            self.buf.append("\n")

    def handle_data(self, data: str) -> None:
        if self.hidden:
            return
        if self.heading_level:
            self.heading_buf.append(data)
        elif self.cell is not None:
            self.cell.append(data)
        elif self.table is None:
            self.buf.append(data)

    def handle_comment(self, data: str) -> None:
        self.dropped["comments"] += 1


def read_html(text: str) -> Read:
    if "__DATABRICKS_NOTEBOOK_MODEL" in text:
        raise Unsupported(
            "a Databricks HTML notebook export (its content is encoded, not visible text): export the "
            "notebook as IPython (.ipynb) instead"
        )
    p = _Html()
    p.feed(text)
    p.close()
    p._flush()
    notes = [f"{n} {what} dropped" for what, n in p.dropped.items() if n]
    if p.images:
        notes.append(f"{p.images} images skipped")
    return Read(p.blocks, notes)


# --- notebooks ------------------------------------------------------------------------------------------------


def _source(value: object) -> str:
    return "".join(value) if isinstance(value, list) else str(value or "")


def read_notebook(text: str) -> Read:
    try:
        nb = json.loads(text)
    except ValueError as e:
        raise Unsupported(f"not a valid notebook ({e.__class__.__name__})") from None
    cells = nb.get("cells") if isinstance(nb, dict) else None
    if not isinstance(cells, list):
        raise Unsupported("not a Jupyter notebook (no cells)")
    out = Read()
    path: list[str] = []
    images = 0
    for n, cell in enumerate(cells, 1):
        if not isinstance(cell, dict):
            continue
        kind = cell.get("cell_type")
        src = _source(cell.get("source"))
        if kind == "markdown":
            blocks, path = markdown_blocks(src, path, f"cell {n}, ")
            for b in blocks:
                b.locator = b.locator.rstrip(", ") if b.kind == "table" else f"cell {n}"
            out.blocks += blocks
        elif kind == "code":
            if src.strip():
                out.blocks.append(Block("code", f"cell {n}, code", list(path), src.strip()))
            for o in cell.get("outputs") or []:
                if not isinstance(o, dict):
                    continue
                raw_data = o.get("data")
                data: dict[str, object] = raw_data if isinstance(raw_data, dict) else {}
                if o.get("output_type") == "stream":
                    t = _source(o.get("text")).strip()
                    if t:
                        out.blocks.append(Block("prose", f"cell {n}, output", list(path), t))
                    continue
                html = _source(data.get("text/html"))
                if "<table" in html.lower():
                    r = read_html(html)
                    for b in r.blocks:
                        b.heading = list(path)
                        b.locator = f"cell {n}, output" + (f" ({b.locator})" if b.kind == "table" else "")
                        if b.table is not None and b.table.name.startswith("table "):
                            b.table.name = f"cell {n} {b.table.name}"
                    out.blocks += r.blocks
                elif "text/plain" in data and not any(k.startswith("image/") for k in data):  # a figure's repr
                    t = _source(data.get("text/plain")).strip()
                    if t:
                        out.blocks.append(Block("prose", f"cell {n}, output", list(path), t))
                if any(k.startswith("image/") for k in data):
                    images += 1
    if images:
        out.notes.append(f"{images} image outputs skipped")
    return out


# --- tables ---------------------------------------------------------------------------------------------------


def read_csv(text: str, name: str) -> Read:
    rows = [r for r in csv.reader(io.StringIO(text)) if any(c.strip() for c in r)]
    if not rows:
        return Read(notes=["empty table"])
    width = max(len(r) for r in rows)
    header = [c.strip() for c in rows[0]] + [""] * (width - len(rows[0]))
    body = [[c.strip() for c in r] + [""] * (width - len(r)) for r in rows[1:]]
    return Read([Block("table", "table", [], table=Table(name, header, body))])


def read_parquet(path: Path, name: str) -> Read:
    try:
        import duckdb
    except ImportError:
        raise Unsupported("Parquet needs the data extra (uv sync --extra data), or export it as CSV") from None
    con = duckdb.connect(":memory:")
    try:
        rel = con.execute("SELECT * FROM read_parquet(?)", [str(path)])
        columns = [d[0] for d in rel.description]
        rows = [["" if v is None else str(v) for v in r] for r in rel.fetchall()]
    finally:
        con.close()
    return Read([Block("table", "table", [], table=Table(name, columns, rows))])


# --- PDF ------------------------------------------------------------------------------------------------------


def read_pdf(path: Path, rel: str) -> Read:
    try:
        from pypdf import PdfReader
    except ImportError:
        raise Unsupported("PDFs need the present-docs extra (uv sync --extra present-docs)") from None
    try:
        reader = PdfReader(str(path))
    except Exception as e:
        raise Unsupported(f"the PDF can't be read ({e.__class__.__name__})") from None
    out = Read()
    scanned = []
    slides = "slide" in Path(rel).stem.lower()
    for n, page in enumerate(reader.pages, 1):
        box = page.mediabox
        landscape = float(box.width) > float(box.height)
        unit = "slide" if (slides or landscape) else "page"
        try:
            text = page.extract_text() or ""
        except Exception:
            text = ""
        text = "\n".join(line.rstrip() for line in text.splitlines() if line.strip())
        if not text.strip():
            scanned.append(str(n))
            continue
        out.blocks.append(Block("prose", f"{unit} {n}", [], text))
    if scanned:
        out.notes.append(f"scanned pages skipped (no text layer, no OCR): {', '.join(scanned)}")
    out.notes.append("text that is invisible in the PDF (white or tiny) can't be told apart in its text layer")
    return out
