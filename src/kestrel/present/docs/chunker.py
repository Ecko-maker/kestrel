"""Blocks into chunks (design 1.3). Tables are not prose.

Prose: about 400 tokens with 50 overlapping, split at paragraphs, never across a heading, a cell or a page (each block
is one of those). Tables: a summary chunk and row chunks of up to 20 rows that repeat the header; every cell is kept
for docs_table and the number check; a table over 2,000 rows indexes its summary and first 100 rows only. Code is
indexed (kind code) but never supports a number.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from kestrel.present.docs import BIG_TABLE_INDEXED, BIG_TABLE_ROWS
from kestrel.present.docs.readers import Block, Table

TARGET = 400
OVERLAP = 50
ROWS_PER_CHUNK = 20


def tokens(text: str) -> int:
    """A cheap, stable estimate (about 4 characters a token); only sizes chunks, never billed."""
    return max(1, (len(text) + 3) // 4)


@dataclass
class Chunk:
    kind: str  # prose | code | table_summary | table_rows
    locator: str
    heading: str  # "Report > 3. Results > Churn"
    text: str
    table: int | None = None  # index into Chunked.tables
    rows: tuple[int, int] | None = None  # 1-based, inclusive


@dataclass
class Chunked:
    chunks: list[Chunk] = field(default_factory=list)
    tables: list[tuple[Table, str, str]] = field(default_factory=list)  # (table, locator, heading)


def _md_row(cells: list[str]) -> str:
    return "| " + " | ".join(c.replace("|", "/").replace("\n", " ") for c in cells) + " |"


def _type(values: list[str]) -> str:
    vals = [v for v in values if v.strip()]
    if not vals:
        return "empty"
    num = sum(1 for v in vals if re.fullmatch(r"-?[\d,]*\.?\d+%?", v.replace(" ", "")))
    return "number" if num == len(vals) else "text"


def _split_prose(text: str) -> list[str]:
    paras = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    if not paras:
        return []
    # a paragraph longer than the target is cut at sentences, then at words
    pieces: list[str] = []
    for p in paras:
        if tokens(p) <= TARGET:
            pieces.append(p)
            continue
        cur = ""
        for s in re.split(r"(?<=[.!?])\s+", p):
            while tokens(s) > TARGET:  # a sentence longer than a chunk: cut at the size, at a space if there is one
                cut = s.rfind(" ", 0, TARGET * 4)
                cut = cut if cut > 0 else TARGET * 4
                if cur:
                    pieces.append(cur)
                    cur = ""
                pieces.append(s[:cut].strip())
                s = s[cut:].strip()
            if cur and tokens(cur + " " + s) > TARGET:
                pieces.append(cur)
                cur = s
            else:
                cur = (cur + " " + s).strip()
        if cur:
            pieces.append(cur)
    chunks: list[str] = []
    cur = ""
    for piece in pieces:
        if cur and tokens(cur + "\n\n" + piece) > TARGET:
            chunks.append(cur)
            tail = cur[-OVERLAP * 4 :]
            tail = tail[tail.find(" ") + 1 :] if " " in tail else tail
            cur = tail + "\n\n" + piece
        else:
            cur = (cur + "\n\n" + piece) if cur else piece
    if cur:
        chunks.append(cur)
    return chunks


def chunk(blocks: list[Block]) -> Chunked:
    out = Chunked()
    for b in blocks:
        heading = " > ".join(b.heading)
        if b.kind == "table" and b.table is not None:
            t = b.table
            ti = len(out.tables)
            out.tables.append((t, b.locator, heading))
            types = [_type([r[i] for r in t.rows if i < len(r)]) for i in range(len(t.columns))]
            cols = ", ".join(f"{c or '(unnamed)'} ({ty})" for c, ty in zip(t.columns, types, strict=True))
            big = len(t.rows) > BIG_TABLE_ROWS
            summary = f'Table "{t.name}" ({b.locator}): {len(t.rows)} rows. Columns: {cols}.'
            if big:
                summary += f" Only the first {BIG_TABLE_INDEXED} rows are indexed; docs_table reads the rest."
            out.chunks.append(Chunk("table_summary", b.locator, heading, summary, ti))
            rows = t.rows[:BIG_TABLE_INDEXED] if big else t.rows
            for start in range(0, len(rows), ROWS_PER_CHUNK):
                part = rows[start : start + ROWS_PER_CHUNK]
                text = "\n".join(
                    [
                        f'Table "{t.name}" rows {start + 1}-{start + len(part)}',
                        _md_row(t.columns),
                        _md_row(["---"] * len(t.columns)),
                    ]
                    + [_md_row(r) for r in part]
                )
                loc = f"{b.locator}, rows {start + 1}-{start + len(part)}"
                out.chunks.append(Chunk("table_rows", loc, heading, text, ti, (start + 1, start + len(part))))
        elif b.kind == "code":
            for piece in _split_prose(b.text) or [b.text]:
                out.chunks.append(Chunk("code", b.locator, heading, piece))
        else:
            for piece in _split_prose(b.text):
                out.chunks.append(Chunk("prose", b.locator, heading, piece))
    return out
