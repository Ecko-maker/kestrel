"""`kestrel present add | list | show | remove` and `prep --docs` / `live --docs` (design 1.2, 4.4, 4.5)."""

from __future__ import annotations

import argparse
import shutil
import sys
from collections.abc import Callable
from pathlib import Path

from kestrel.present.docs import INDEX_FILE, NOTICE, DocsError, index_dir

KEEP_ASKING = ("docs-sheet.json", "docs-sheet.md", "summary.md", "parking.jsonl")


def add_parsers(ps: argparse._SubParsersAction) -> None:
    a = ps.add_parser("add", help="index a folder of exported analysis files (local; documents mode)")
    a.add_argument("folder", type=Path, help="the folder of exports (.ipynb, .html, .csv, .parquet, .pdf, .md, .txt)")
    a.add_argument("--name", help="the index's name (default: the folder's name)")
    a.add_argument(
        "--root", type=Path, default=Path("presentations"), help="where indexes live (default presentations/)"
    )
    b = ps.add_parser("list", help="documents indexes: name, files, chunks, embedder")
    b.add_argument("--root", type=Path, default=Path("presentations"))
    c = ps.add_parser("show", help="what an index holds: files indexed and skipped, with reasons")
    c.add_argument("name")
    c.add_argument("--root", type=Path, default=Path("presentations"))
    d = ps.add_parser("remove", help="delete an index (asks before deleting its cue sheet and summaries)")
    d.add_argument("name")
    d.add_argument("--yes", action="store_true", help="also delete the cue sheet and summaries without asking")
    d.add_argument("--root", type=Path, default=Path("presentations"))


def add(args: argparse.Namespace, write: Callable[[str], None] = print) -> int:
    from kestrel.present.docs.embed import get_embedder
    from kestrel.present.docs.index import DocIndex

    name = args.name or Path(args.folder).resolve().name
    folder = index_dir(name, args.root)
    write(NOTICE)
    embedder, why = get_embedder()
    idx = DocIndex(folder, create=True)
    try:
        rep = idx.add(args.folder, embedder, why)
        counts = idx.counts()
    finally:
        idx.close()
    write(
        f"Index {name}: {counts['files']} files, {counts['chunks']} passages, {counts['tables']} tables "
        f"({rep.added} added, {rep.changed} changed, {rep.unchanged} unchanged, {rep.removed} removed)."
    )
    if rep.skipped:
        write(f"{len(rep.skipped)} skipped or dropped (`kestrel present show {name}` lists why).")
    if rep.keyword_only:
        write(f"Keyword search only: {rep.keyword_only}. Start Ollama and add again for meaning search.")
    else:
        write(f"Embedded locally: {counts['embedded']} of {counts['chunks']} passages.")
    return 0


def list_indexes(args: argparse.Namespace, write: Callable[[str], None] = print) -> int:
    from kestrel.present.docs.index import DocIndex

    root = Path(args.root)
    found = sorted(p.parent for p in root.glob(f"*/{INDEX_FILE}")) if root.is_dir() else []
    if not found:
        write("No documents indexes yet (kestrel present add <folder>).")
        return 0
    for f in found:
        try:
            idx = DocIndex(f)
        except DocsError as e:
            write(f"{f.name}: {e}")
            continue
        try:
            c, emb = idx.counts(), idx.embedder_info()
        finally:
            idx.close()
        what = f"{emb['name']} ({emb['digest']})" if emb else "keyword only"
        write(f"{f.name}: {c['files']} files, {c['chunks']} passages, {c['tables']} tables, {what}")
    return 0


def show(args: argparse.Namespace, write: Callable[[str], None] = print) -> int:
    from kestrel.present.docs.index import DocIndex

    idx = DocIndex(index_dir(args.name, args.root))
    try:
        c = idx.counts()
        emb = idx.embedder_info()
        write(
            f"Index {args.name}: {c['files']} files, {c['chunks']} passages ({c['embedded']} embedded), "
            f"{c['tables']} tables; embedder {emb['name'] + ' ' + emb['digest'] if emb else 'none (keyword only)'}."
        )
        write("Indexed:")
        for path, date, n in idx.documents():
            write(f"  {path} ({date}): {n} passages")
        skipped = idx.skipped()
        write(f"Skipped or dropped ({len(skipped)}):" if skipped else "Skipped or dropped: none.")
        for path, reason in skipped:
            write(f"  {path}: {reason}")
        notes = idx.notes()
        if notes:
            write("Notes:")
            for path, note in notes:
                write(f"  {path}: {note}")
    finally:
        idx.close()
    return 0


def remove(args: argparse.Namespace, read: Callable[[str], str] = input, write: Callable[[str], None] = print) -> int:
    folder = index_dir(args.name, args.root)
    db = folder / INDEX_FILE
    if not db.is_file():
        write(f"No index named {args.name}.")
        return 2
    db.unlink()
    write(f"Deleted the index {args.name}.")
    others = [folder / n for n in KEEP_ASKING if (folder / n).is_file()]
    if others:
        names = ", ".join(p.name for p in others)
        yes = args.yes or read(f"Also delete {names}? [y/N] ").strip().lower() in ("y", "yes")
        if yes:
            for p in others:
                p.unlink()
            write(f"Deleted {names}.")
        else:
            write(f"Kept {names}.")
    if folder.is_dir() and not any(folder.iterdir()):
        shutil.rmtree(folder)
    return 0


def hosted_note(provider: str) -> str | None:
    """Before prep or live on a hosted model (design 1.2). Groq gets the owner's notice; another hosted provider
    gets a line naming it, since the notice names Groq."""
    if provider == "ollama":
        return None
    if provider == "groq":
        return NOTICE
    return (
        f"Excerpts from these files are sent to {provider} (a hosted service). For confidential material use "
        "Ollama (local, not measured)."
    )


def run(args: argparse.Namespace, llm: object, provider: str, model: str) -> int:
    """prep --docs / live --docs, after the provider is built."""
    from kestrel.present.docs.embed import get_embedder
    from kestrel.present.docs.index import DocIndex
    from kestrel.present.docs.session import DocsSession, DocsTracer, console, load_prepared, prep

    folder = index_dir(args.docs, getattr(args, "root", Path("presentations")))
    idx = DocIndex(folder)
    try:
        embedder = None
        if idx.has_vectors():
            embedder, why = get_embedder()
            if embedder is None:
                print(f"Keyword search only this session: {why}.", file=sys.stderr)
            elif idx.embedder_info() != {
                "name": embedder.name,
                "digest": embedder.digest,
                "dimension": embedder.dimension,
            }:
                raise DocsError(
                    f"{args.docs} was embedded with another model: `kestrel present remove` it and add again"
                )
        if note := hosted_note(provider):
            print(note)
        session = DocsSession(folder, idx, embedder, llm, DocsTracer())  # type: ignore[arg-type]
        if args.present_command == "prep":
            brief = Path(args.brief).read_text(encoding="utf-8") if args.brief else None
            out = prep(session, provider, model, brief)
            print(f"Cue sheet: {out}")
            return 0
        session.prepared_cards = load_prepared(folder, provider, model, embedder, idx.state())
        console(session)
        return 0
    finally:
        idx.close()
