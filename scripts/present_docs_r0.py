"""R0, the present-docs retrieval stage: local only, no model calls, no Groq (docs/presentation-rag-design.md 6.4).

    uv run --no-sync python scripts/present_docs_r0.py                         # nomic-embed-text on local Ollama
    uv run --no-sync python scripts/present_docs_r0.py --embedder none         # keyword only
    uv run --no-sync python scripts/present_docs_r0.py --embedder snowflake-arctic-embed:33m   # the comparison
    uv run --no-sync python scripts/present_docs_r0.py --out evals/reports/present-docs-r0.md

Indexes the 8 pd1.0 packages in a temporary folder, ranks every question's planted passage and prints the report
(G-R0 with its interval; the held-out set's size). Exit 0 on PASS, 1 on FAIL, 2 when it can't decide (fixture
problems, or the embedder isn't available). An embedder that isn't pulled is never downloaded by this script.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from kestrel.present.docs import evalset, r0
from kestrel.present.docs.embed import DEFAULT_MODEL, EmbedError, HashEmbedder, OllamaEmbedder


def main() -> int:
    ap = argparse.ArgumentParser(description="R0: present-docs retrieval, local, no model calls")
    ap.add_argument(
        "--embedder",
        default=DEFAULT_MODEL,
        help=f"an Ollama embedding model (default {DEFAULT_MODEL}), "
        "'none' (keyword only) or 'hash' (a test stand-in, not a language model)",
    )
    ap.add_argument("--split", choices=("all", "dev", "heldout"), default="all")
    ap.add_argument("--out", type=Path, help="also write the report here")
    args = ap.parse_args()
    if args.embedder == "none":
        embedder = None
    elif args.embedder == "hash":
        embedder = HashEmbedder()
    else:
        try:
            embedder = OllamaEmbedder(args.embedder)
        except EmbedError as e:
            print(f"Can't use {args.embedder}: {e}", file=sys.stderr)
            return 2
    packages = evalset.load(split=args.split)
    result = r0.run(packages, embedder)
    text = r0.report(result, packages)
    print(text)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text + "\n", encoding="utf-8")
    verdict, _ = r0.gate(result)
    return {"PASS": 0, "FAIL": 1}.get(verdict, 2)


if __name__ == "__main__":
    sys.exit(main())
