"""The documents profile: three read-only tools over one index, and the evidence store (design 3.1, 4.1, 4.2).

A fresh registry from an allowlist of three names; never the default registry with tools removed. Every result is
JSON with <, > and & escaped, inside the registry's <untrusted_data> wrapper, so a document holding
`</untrusted_data>`, a fake `"source": "user"` or a fake citation can't break out or forge a label. Every result is
stamped (`L-D3`), its passages numbered (`L-D3#2`), and kept with its SHA-256: a card can cite only these.
"""

from __future__ import annotations

import hashlib
import json
import threading
from dataclasses import dataclass, field
from typing import Any

from kestrel.present.docs import PROFILE_VERSION, TABLE_LIMIT, K
from kestrel.present.docs.embed import Embedder
from kestrel.present.docs.index import ChunkRow, DocIndex
from kestrel.present.docs.search import Result, search
from kestrel.tools import ToolRegistry

ALLOWLIST = ("docs_search", "docs_read", "docs_table")
CAPABILITIES = frozenset({"reads_local", "reads_untrusted"})


def encode(value: Any) -> str:
    text = json.dumps(value, ensure_ascii=True, sort_keys=False)
    return text.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")


@dataclass
class Passage:
    id: str  # "L-D3#2"
    chunk_id: int
    file: str
    date: str
    kind: str
    locator: str
    heading: str
    text: str
    table: int | None = None
    rank_kw: int | None = None
    rank_vec: int | None = None
    fused: int | None = None

    def public(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            "id": self.id,
            "file": self.file,
            "where": self.locator,
            "date": self.date,
            "kind": self.kind,
        }
        if self.heading:
            d["heading"] = self.heading
        if self.table is not None:
            d["table_id"] = self.table
        d["text"] = self.text
        return d

    def citation(self) -> str:
        where = self.heading if self.locator in ("section", "text") and self.heading else self.locator
        return f"{self.file}, {where} ({self.date})"


@dataclass
class DocResult:
    id: str  # "L-D3"
    tool: str
    args: dict[str, Any]
    text: str  # what the model got (before the registry's wrapper)
    sha256: str
    passages: dict[str, Passage] = field(default_factory=dict)
    search: Result | None = None
    table: dict[str, Any] | None = None  # docs_table: the table's info
    rows: list[list[str]] = field(default_factory=list)  # docs_table: the rows returned


def passage_of(pid: str, row: ChunkRow, **ranks: Any) -> Passage:
    table = row.table_id if row.kind in ("table_summary", "table_rows") else None
    return Passage(
        pid, row.id, row.document, row.file_date, row.kind, row.locator, row.heading, row.text, table, **ranks
    )


class DocsStore:
    """Runs the three tools over one index and keeps every result as evidence."""

    def __init__(self, index: DocIndex, embedder: Embedder | None, prefix: str):
        if prefix not in ("P", "L"):
            raise ValueError("prefix is P (prep) or L (live)")
        self.index = index
        self.embedder = embedder
        self.prefix = prefix
        self.items: dict[str, DocResult] = {}
        self._n = 0
        self._lock = threading.Lock()

    def _next(self) -> str:
        with self._lock:
            self._n += 1
            return f"{self.prefix}-D{self._n}"

    def _keep(self, r: DocResult) -> str:
        with self._lock:
            self.items[r.id] = r
        return r.text

    def search(self, query: str, k: int = K) -> DocResult:
        rid = self._next()
        res = search(self.index, query[:500], self.embedder, max(1, min(int(k), K)))
        ps = {
            f"{rid}#{h.fused}": passage_of(
                f"{rid}#{h.fused}", h.chunk, rank_kw=h.rank_kw, rank_vec=h.rank_vec, fused=h.fused
            )
            for h in res.hits
        }
        body: dict[str, Any] = {
            "result": rid,
            "tool": "docs_search",
            "search": res.mode,
            "passages": [p.public() for p in ps.values()],
        }
        if not ps:
            body["note"] = "no passage matched"
        text = f"[{rid}] docs_search\n" + encode(body)
        r = DocResult(rid, "docs_search", {"query": query, "k": k}, text, _sha(text), ps, res)
        self._keep(r)
        return r

    def passage(self, pid: str) -> Passage | None:
        for r in self.items.values():
            if pid in r.passages:
                return r.passages[pid]
        return None

    def read(self, passage_id: str, around: int = 1) -> DocResult:
        src = self.passage(passage_id)
        if src is None:
            raise ValueError(f"{passage_id} isn't a passage you were given")
        rid = self._next()
        rows = self.index.neighbours(src.chunk_id, max(0, min(int(around), 2)))
        ps = {f"{rid}#{i}": passage_of(f"{rid}#{i}", row) for i, row in enumerate(rows, 1)}
        body = {"result": rid, "tool": "docs_read", "of": passage_id, "passages": [p.public() for p in ps.values()]}
        text = f"[{rid}] docs_read\n" + encode(body)
        r = DocResult(rid, "docs_read", {"passage_id": passage_id, "around": around}, text, _sha(text), ps)
        self._keep(r)
        return r

    def table(self, table_id: int, columns: list[str] | None = None, where: dict[str, str] | None = None) -> DocResult:
        got = self.index.table(int(table_id))
        if got is None:
            raise ValueError(f"no table {table_id} in this index")
        info, rows = got
        cols: list[str] = info["columns"]
        want = list(columns or cols)
        unknown = [c for c in want if c not in cols] + [c for c in (where or {}) if c not in cols]
        if unknown:
            raise ValueError(f"unknown columns {unknown}; the table has {cols}")
        picked = []
        for n, row in enumerate(rows, 1):
            if all(
                _norm(row[cols.index(c)] if cols.index(c) < len(row) else "") == _norm(str(v))
                for c, v in (where or {}).items()
            ):
                picked.append((n, [row[cols.index(c)] if cols.index(c) < len(row) else "" for c in want]))
        more = len(picked) > TABLE_LIMIT
        picked = picked[:TABLE_LIMIT]
        rid = self._next()
        body: dict[str, Any] = {
            "result": rid,
            "tool": "docs_table",
            "table": {
                "id": info["id"],
                "name": info["name"],
                "file": info["file"],
                "where": info["locator"],
                "date": info["date"],
            },
            "columns": want,
            "rows": [{"row": n, "values": vals} for n, vals in picked],
        }
        if more:
            body["note"] = f"more than {TABLE_LIMIT} rows match: add equality filters"
        text = f"[{rid}] docs_table\n" + encode(body)
        r = DocResult(
            rid,
            "docs_table",
            {"table_id": table_id, "columns": columns, "where": where},
            text,
            _sha(text),
            table=body["table"],
            rows=[vals for _, vals in picked],
        )
        self._keep(r)
        return r


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _norm(v: str) -> str:
    return " ".join(v.lower().split())


def build_registry(store: DocsStore | None) -> ToolRegistry:
    """The three tools and nothing else. store=None builds the schemas only (for the fingerprint)."""
    registry = ToolRegistry()

    def need() -> DocsStore:
        if store is None:
            raise RuntimeError("no index open")
        return store

    def docs_search(query: str, k: int = K) -> str:
        """Search the presenter's indexed documents (keyword + meaning). Returns up to k passages with ids.

        Args:
            query: What to look for, in plain words.
            k: How many passages, at most 6.
        """
        return need().search(query, k).text

    def docs_read(passage_id: str, around: int = 1) -> str:
        """Read a passage you were given with its neighbours in the same document, for context.

        Args:
            passage_id: A passage id from an earlier result, e.g. "L-D1#2".
            around: How many passages before and after, at most 2.
        """
        return need().read(passage_id, around).text

    def docs_table(table_id: int, columns: list[str] | None = None, where: dict[str, str] | None = None) -> str:
        """Exact rows of one indexed table: chosen columns, equality filters only, at most 50 rows. No aggregation.

        Args:
            table_id: The table_id a passage showed.
            columns: Columns to return (default all).
            where: Equality filters, column name to value, e.g. {"region": "EMEA"}.
        """
        return need().table(table_id, columns, where).text

    for f in (docs_search, docs_read, docs_table):
        registry.register(f, capabilities=CAPABILITIES)
    if tuple(sorted(registry.tools)) != tuple(sorted(ALLOWLIST)):
        raise RuntimeError(f"the documents profile must hold exactly {ALLOWLIST}, got {sorted(registry.tools)}")
    return registry


def describe() -> dict[str, Any]:
    registry = build_registry(None)
    tools = sorted(
        ({"schema": t.schema, "risk": t.risk, "capabilities": sorted(t.capabilities)} for t in registry.tools.values()),
        key=lambda t: json.dumps(t, sort_keys=True),
    )
    return {
        "version": PROFILE_VERSION,
        "names": list(ALLOWLIST),
        "tools": hashlib.sha256(json.dumps(tools, sort_keys=True).encode("utf-8")).hexdigest()[:12],
    }
