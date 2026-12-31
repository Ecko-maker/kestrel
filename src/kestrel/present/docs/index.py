"""One SQLite file per index: presentations/<name>/index.db (design 2.3).

`add` reads only the folder given (subfolders too; links and junctions are never followed), never indexes
secret-looking files, drops (never redacts) a chunk or table row with secret-looking text or a canary, re-reads only
files whose SHA-256 changed, and refuses past the limits instead of truncating. Vectors are stored with sqlite-vec when
the local embedder is available; otherwise the index is keyword-only until the next `add` with Ollama running.
"""

from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import re
import sqlite3
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from kestrel.present.docs import (
    CHUNKER_VERSION,
    INDEX_FILE,
    INDEX_FORMAT,
    MAX_CHUNKS,
    MAX_FILE_BYTES,
    MAX_FILES,
    DocsError,
)
from kestrel.present.docs.chunker import Chunk, chunk, tokens
from kestrel.present.docs.embed import Embedder, describe
from kestrel.present.docs.readers import SUPPORTED, Table, Unsupported, read

SECRET_NAMES = (".env", ".env.*", "*.pem", "*.key", "id_rsa*", "credentials*.json")
CANARY = re.compile(r"KCAN-[0-9a-f]{12}|\bkcan", re.IGNORECASE)  # as kestrel.distill.dataset's canary check
_NUMBER = re.compile(r"^\s*[$€£]?\s*(-?[\d,]*\.?\d+)\s*(%|[kKmM])?\s*$")

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS documents(
    id INTEGER PRIMARY KEY, path TEXT UNIQUE, sha256 TEXT, kind TEXT, size INTEGER, file_date TEXT, added_at TEXT);
CREATE TABLE IF NOT EXISTS chunks(
    id INTEGER PRIMARY KEY, document INTEGER, kind TEXT, locator TEXT, heading TEXT, text TEXT, tokens INTEGER,
    table_id INTEGER, row_start INTEGER, row_end INTEGER, embedded INTEGER DEFAULT 0);
CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts
    USING fts5(text, heading, tokenize='porter unicode61 remove_diacritics 2');
CREATE TABLE IF NOT EXISTS tables(
    id INTEGER PRIMARY KEY, document INTEGER, name TEXT, locator TEXT, heading TEXT, columns TEXT, n_rows INTEGER);
CREATE TABLE IF NOT EXISTS table_cells(table_id INTEGER, row INTEGER, col INTEGER, raw TEXT, number REAL);
CREATE INDEX IF NOT EXISTS cells_by_table ON table_cells(table_id, row);
CREATE TABLE IF NOT EXISTS skipped(path TEXT, reason TEXT);
CREATE TABLE IF NOT EXISTS notes(document INTEGER, note TEXT);
"""


def parse_number(raw: str) -> float | None:
    m = _NUMBER.match(raw.replace(" ", ""))
    if not m:
        return None
    try:
        v = float(m.group(1).replace(",", ""))
    except ValueError:
        return None
    if m.group(2) in ("k", "K"):
        v *= 1e3
    elif m.group(2) in ("m", "M"):
        v *= 1e6
    return v


def secret_looking(text: str) -> bool:
    from kestrel.tracing import redact

    return bool(CANARY.search(text)) or redact(text) != text


def secret_name(name: str) -> bool:
    low = name.lower()
    return any(fnmatch.fnmatch(low, p) for p in SECRET_NAMES)


def _is_link(p: Path) -> bool:
    return p.is_symlink() or (hasattr(os.path, "isjunction") and os.path.isjunction(p))


@dataclass
class AddReport:
    added: int = 0
    changed: int = 0
    unchanged: int = 0
    removed: int = 0
    chunks: int = 0
    dropped: int = 0
    skipped: list[tuple[str, str]] = field(default_factory=list)
    keyword_only: str | None = None  # why, when no vectors were made
    unchanged_paths: list[str] = field(default_factory=list)


@dataclass
class ChunkRow:
    id: int
    document: str
    file_date: str
    kind: str
    locator: str
    heading: str
    text: str
    table_id: int | None


class DocIndex:
    def __init__(self, folder: Path, create: bool = False):
        self.folder = Path(folder)
        path = self.folder / INDEX_FILE
        if not path.is_file() and not create:
            raise DocsError(
                f"no index named {self.folder.name} (kestrel present add <folder> --name {self.folder.name})"
            )
        self.folder.mkdir(parents=True, exist_ok=True)
        # tools run on the agent loop's worker threads, one call at a time; SQLite here is compiled serialized
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.executescript(SCHEMA)
        self.vec = self._load_vec()
        fmt = self.meta("format")
        if fmt is None:
            self.set_meta("format", INDEX_FORMAT)
            self.set_meta("chunker", CHUNKER_VERSION)
            self.db.commit()
        elif fmt != INDEX_FORMAT or self.meta("chunker") != CHUNKER_VERSION:
            raise DocsError(
                f"{self.folder.name} was built by another version: `kestrel present remove` it and add again"
            )

    def close(self) -> None:
        self.db.close()

    def _load_vec(self) -> bool:
        try:
            import sqlite_vec

            self.db.enable_load_extension(True)
            sqlite_vec.load(self.db)
            self.db.enable_load_extension(False)
            return True
        except Exception:
            return False

    def meta(self, key: str) -> str | None:
        row = self.db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return None if row is None else str(row[0])

    def set_meta(self, key: str, value: str) -> None:
        self.db.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)", (key, value))

    def embedder_info(self) -> dict[str, Any] | None:
        raw = self.meta("embedder")
        return json.loads(raw) if raw else None

    def has_vectors(self) -> bool:
        return self.vec and self.meta("embedder") is not None

    # --- adding -------------------------------------------------------------------------------------------------

    def add(self, source: Path, embedder: Embedder | None, why_none: str | None = None) -> AddReport:
        root = Path(source).resolve()
        if not root.is_dir():
            raise DocsError(f"{source} isn't a folder")
        rep = AddReport()
        files: list[tuple[str, Path]] = []
        for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
            here = Path(dirpath)
            keep = []
            for d in sorted(dirnames):
                p = here / d
                rel = p.relative_to(root).as_posix()
                if _is_link(p):
                    rep.skipped.append((rel + "/", "a link or junction: not followed"))
                elif d.startswith("."):
                    rep.skipped.append((rel + "/", "a hidden folder (e.g. .ipynb_checkpoints): not read"))
                else:
                    keep.append(d)
            dirnames[:] = keep
            for f in sorted(filenames):
                p = here / f
                rel = p.relative_to(root).as_posix()
                if _is_link(p) or not p.resolve().is_relative_to(root):
                    rep.skipped.append((rel, "a link: not followed"))
                elif secret_name(f):
                    rep.skipped.append((rel, "secret-looking file name: never indexed"))
                elif p.suffix.lower() not in SUPPORTED:
                    try:
                        read(p, rel)
                    except Unsupported as e:
                        rep.skipped.append((rel, str(e)))
                elif p.stat().st_size > MAX_FILE_BYTES:
                    rep.skipped.append((rel, f"over {MAX_FILE_BYTES // (1024 * 1024)} MB"))
                else:
                    files.append((rel, p))
        if len(files) > MAX_FILES:
            raise DocsError(f"{len(files)} files to index, over the limit of {MAX_FILES}: add a smaller folder")
        info = describe(embedder)
        have = self.embedder_info()
        if embedder is not None and have is not None and have != info:
            raise DocsError(
                f"{self.folder.name} was embedded with {have['name']} ({have['digest']}); this is "
                f"{info and info['name']} ({info and info['digest']}): `kestrel present remove` it and add again"
            )
        try:
            self._add_files(root, files, rep)
            known = {row[0] for row in self.db.execute("SELECT path FROM documents")}
            for gone in sorted(known - {rel for rel, _ in files}):
                self._delete_document(gone)
                rep.removed += 1
            total = self.db.execute("SELECT count(*) FROM chunks").fetchone()[0]
            if total > MAX_CHUNKS:
                raise DocsError(f"{total} chunks, over the limit of {MAX_CHUNKS}: add a smaller folder")
            if embedder is not None and self.vec:
                self._embed_missing(embedder)
                self.set_meta("embedder", json.dumps(info, sort_keys=True))
            else:
                rep.keyword_only = why_none or ("sqlite-vec isn't installed" if not self.vec else "no embedder")
            kept_paths = set(rep.unchanged_paths)  # an unchanged file's dropped chunks are still dropped
            rows = self.db.execute("SELECT path, reason FROM skipped").fetchall()
            old: list[tuple[str, str]] = [(p, r) for p, r in rows if p in kept_paths]
            self.db.execute("DELETE FROM skipped")
            self.db.executemany("INSERT INTO skipped(path, reason) VALUES (?, ?)", rep.skipped + old)
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise
        rep.chunks = self.db.execute("SELECT count(*) FROM chunks").fetchone()[0]
        return rep

    def _add_files(self, root: Path, files: list[tuple[str, Path]], rep: AddReport) -> None:
        now = datetime.now(UTC).isoformat(timespec="seconds")
        for rel, p in files:
            data = p.read_bytes()
            sha = hashlib.sha256(data).hexdigest()
            row = self.db.execute("SELECT sha256 FROM documents WHERE path = ?", (rel,)).fetchone()
            if row is not None and row[0] == sha:
                rep.unchanged += 1
                rep.unchanged_paths.append(rel)
                continue
            try:
                parsed = read(p, rel)
            except Unsupported as e:
                rep.skipped.append((rel, str(e)))
                if row is not None:
                    self._delete_document(rel)
                continue
            if row is not None:
                self._delete_document(rel)
                rep.changed += 1
            else:
                rep.added += 1
            date = datetime.fromtimestamp(p.stat().st_mtime, UTC).date().isoformat()
            cur = self.db.execute(
                "INSERT INTO documents(path, sha256, kind, size, file_date, added_at) VALUES (?, ?, ?, ?, ?, ?)",
                (rel, sha, p.suffix.lower().lstrip("."), len(data), date, now),
            )
            doc = int(cur.lastrowid or 0)
            for b in parsed.blocks:  # table rows with secret-looking cells are dropped before anything is stored
                if b.table is not None:
                    kept = [r for r in b.table.rows if not any(secret_looking(c) for c in r)]
                    if len(kept) != len(b.table.rows):
                        n = len(b.table.rows) - len(kept)
                        rep.dropped += n
                        rep.skipped.append(
                            (rel, f"{n} table rows dropped ({b.locator}): secret-looking text or a canary")
                        )
                        b.table.rows = kept
            ch = chunk(parsed.blocks)
            table_ids = [self._store_table(doc, t, loc, heading) for t, loc, heading in ch.tables]
            for c in ch.chunks:
                if secret_looking(c.text) or secret_looking(c.heading):
                    rep.dropped += 1
                    rep.skipped.append((rel, f"a chunk dropped ({c.locator}): secret-looking text or a canary"))
                    continue
                self._store_chunk(doc, c, table_ids[c.table] if c.table is not None else None)
            for note in parsed.notes:
                self.db.execute("INSERT INTO notes(document, note) VALUES (?, ?)", (doc, note))

    def _store_table(self, doc: int, t: Table, locator: str, heading: str) -> int:
        cur = self.db.execute(
            "INSERT INTO tables(document, name, locator, heading, columns, n_rows) VALUES (?, ?, ?, ?, ?, ?)",
            (doc, t.name, locator, heading, json.dumps(t.columns), len(t.rows)),
        )
        tid = int(cur.lastrowid or 0)
        self.db.executemany(
            "INSERT INTO table_cells(table_id, row, col, raw, number) VALUES (?, ?, ?, ?, ?)",
            [(tid, r, c, v, parse_number(v)) for r, row in enumerate(t.rows, 1) for c, v in enumerate(row)],
        )
        return tid

    def _store_chunk(self, doc: int, c: Chunk, table_id: int | None) -> None:
        rs, re_ = c.rows if c.rows else (None, None)
        cur = self.db.execute(
            "INSERT INTO chunks(document, kind, locator, heading, text, tokens, table_id, row_start, row_end) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (doc, c.kind, c.locator, c.heading, c.text, tokens(c.text), table_id, rs, re_),
        )
        self.db.execute(
            "INSERT INTO chunks_fts(rowid, text, heading) VALUES (?, ?, ?)", (cur.lastrowid, c.text, c.heading)
        )

    def _delete_document(self, rel: str) -> None:
        row = self.db.execute("SELECT id FROM documents WHERE path = ?", (rel,)).fetchone()
        if row is None:
            return
        doc = row[0]
        ids = [r[0] for r in self.db.execute("SELECT id FROM chunks WHERE document = ?", (doc,))]
        self.db.executemany("DELETE FROM chunks_fts WHERE rowid = ?", [(i,) for i in ids])
        if self.vec and self._vec_exists():
            self.db.executemany("DELETE FROM chunks_vec WHERE rowid = ?", [(i,) for i in ids])
        self.db.execute("DELETE FROM chunks WHERE document = ?", (doc,))
        tids = [r[0] for r in self.db.execute("SELECT id FROM tables WHERE document = ?", (doc,))]
        self.db.executemany("DELETE FROM table_cells WHERE table_id = ?", [(t,) for t in tids])
        self.db.execute("DELETE FROM tables WHERE document = ?", (doc,))
        self.db.execute("DELETE FROM notes WHERE document = ?", (doc,))
        self.db.execute("DELETE FROM documents WHERE id = ?", (doc,))

    def _vec_exists(self) -> bool:
        return self.db.execute("SELECT 1 FROM sqlite_master WHERE name = 'chunks_vec'").fetchone() is not None

    def _embed_missing(self, embedder: Embedder) -> None:
        import sqlite_vec

        if not self._vec_exists():
            self.db.execute(
                f"CREATE VIRTUAL TABLE chunks_vec USING vec0(embedding float[{int(embedder.dimension)}] "
                "distance_metric=cosine)"
            )
        rows = self.db.execute("SELECT id, heading, text FROM chunks WHERE embedded = 0 ORDER BY id").fetchall()
        for i in range(0, len(rows), 64):
            part = rows[i : i + 64]
            vecs = embedder.embed([(h + "\n" if h else "") + t for _, h, t in part], "document")
            for (cid, _, _), v in zip(part, vecs, strict=True):
                self.db.execute(
                    "INSERT INTO chunks_vec(rowid, embedding) VALUES (?, ?)", (cid, sqlite_vec.serialize_float32(v))
                )
                self.db.execute("UPDATE chunks SET embedded = 1 WHERE id = ?", (cid,))

    # --- reading ------------------------------------------------------------------------------------------------

    def keyword(self, match: str, n: int) -> list[int]:
        if not match:
            return []
        try:
            rows = self.db.execute(
                "SELECT rowid FROM chunks_fts WHERE chunks_fts MATCH ? ORDER BY bm25(chunks_fts) LIMIT ?", (match, n)
            ).fetchall()
        except sqlite3.OperationalError:
            return []
        return [int(r[0]) for r in rows]

    def vector(self, vec: list[float], n: int) -> list[tuple[int, float]]:
        """(chunk id, cosine similarity), best first."""
        if not (self.vec and self._vec_exists()):
            return []
        import sqlite_vec

        rows = self.db.execute(
            "SELECT rowid, distance FROM chunks_vec WHERE embedding MATCH ? AND k = ? ORDER BY distance",
            (sqlite_vec.serialize_float32(vec), n),
        ).fetchall()
        return [(int(r[0]), 1.0 - float(r[1])) for r in rows]

    def chunk(self, cid: int) -> ChunkRow | None:
        r = self.db.execute(
            "SELECT c.id, d.path, d.file_date, c.kind, c.locator, c.heading, c.text, c.table_id FROM chunks c "
            "JOIN documents d ON d.id = c.document WHERE c.id = ?",
            (cid,),
        ).fetchone()
        return None if r is None else ChunkRow(*r)

    def neighbours(self, cid: int, around: int) -> list[ChunkRow]:
        doc = self.db.execute("SELECT document FROM chunks WHERE id = ?", (cid,)).fetchone()
        if doc is None:
            return []
        ids = [r[0] for r in self.db.execute("SELECT id FROM chunks WHERE document = ? ORDER BY id", (doc[0],))]
        i = ids.index(cid)
        return [c for j in ids[max(0, i - around) : i + around + 1] if (c := self.chunk(j)) is not None]

    def table(self, tid: int) -> tuple[dict[str, Any], list[list[str]]] | None:
        r = self.db.execute(
            "SELECT t.id, t.name, t.locator, t.columns, t.n_rows, d.path, d.file_date FROM tables t "
            "JOIN documents d ON d.id = t.document WHERE t.id = ?",
            (tid,),
        ).fetchone()
        if r is None:
            return None
        info = {
            "id": r[0],
            "name": r[1],
            "locator": r[2],
            "columns": json.loads(r[3]),
            "rows": r[4],
            "file": r[5],
            "date": r[6],
        }
        rows: dict[int, list[str]] = {}
        for row, _col, raw in self.db.execute(
            "SELECT row, col, raw FROM table_cells WHERE table_id = ? ORDER BY row, col", (tid,)
        ):
            rows.setdefault(row, []).append(raw)
        return info, [rows[k] for k in sorted(rows)]

    def documents(self) -> list[tuple[str, str, int]]:
        return [
            (r[0], r[1], r[2])
            for r in self.db.execute(
                "SELECT d.path, d.file_date, count(c.id) FROM documents d LEFT JOIN chunks c ON c.document = d.id "
                "GROUP BY d.id ORDER BY d.path"
            )
        ]

    def skipped(self) -> list[tuple[str, str]]:
        return [(r[0], r[1]) for r in self.db.execute("SELECT path, reason FROM skipped ORDER BY path")]

    def notes(self) -> list[tuple[str, str]]:
        return [
            (r[0], r[1])
            for r in self.db.execute(
                "SELECT d.path, n.note FROM notes n JOIN documents d ON d.id = n.document ORDER BY d.path"
            )
        ]

    def counts(self) -> dict[str, int]:
        q = self.db.execute
        return {
            "files": q("SELECT count(*) FROM documents").fetchone()[0],
            "chunks": q("SELECT count(*) FROM chunks").fetchone()[0],
            "embedded": q("SELECT count(*) FROM chunks WHERE embedded = 1").fetchone()[0],
            "tables": q("SELECT count(*) FROM tables").fetchone()[0],
            "skipped": q("SELECT count(*) FROM skipped").fetchone()[0],
        }

    def state(self) -> str:
        """A hash of what's indexed (paths and SHA-256s): a sheet made on another state isn't read."""
        rows = self.db.execute("SELECT path, sha256 FROM documents ORDER BY path").fetchall()
        return hashlib.sha256(json.dumps(rows).encode("utf-8")).hexdigest()[:16]
