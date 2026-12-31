"""A development run of the documents mode on the pd1.0 packages: local Ollama only, never Groq, not counted.

    uv run --no-sync python scripts/present_docs_devrun.py --split dev                    # qwen2.5:7b by default
    uv run --no-sync python scripts/present_docs_devrun.py --split dev --model qwen3:4b-instruct-2507-q4_K_M
    uv run --no-sync python scripts/present_docs_devrun.py --split dev --limit 3 --out dev-run.md

Runs every question through the real session (abstention gate, live run, card checks) and prints the checks of design
6.3 with intervals next to the proposed bars. Refuses any provider but Ollama on this computer: measured runs on
Groq need their own approval lines (docs/presentation-rag-design.md 6.6). Prints no passage, answer or question text.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from kestrel.present.docs import devrun, evalset
from kestrel.present.docs.embed import EmbedError, OllamaEmbedder, _root


def main() -> int:
    ap = argparse.ArgumentParser(description="present-docs development run (local Ollama only)")
    ap.add_argument("--model", default="qwen2.5:7b", help="an Ollama chat model already pulled (default qwen2.5:7b)")
    ap.add_argument("--split", choices=("dev", "heldout", "all"), default="dev")
    ap.add_argument("--limit", type=int, help="the first N questions of each package")
    ap.add_argument("--keyword-only", action="store_true", help="no embeddings")
    ap.add_argument("--out", type=Path)
    args = ap.parse_args()
    try:
        _root(os.environ)  # refuses an OLLAMA_BASE_URL that isn't this computer
        embedder = None if args.keyword_only else OllamaEmbedder()
    except EmbedError as e:
        print(e, file=sys.stderr)
        return 2
    from kestrel.llm import LLMError, build_llm

    try:
        llm, _ = build_llm(["ollama"], args.model)
    except LLMError as e:
        print(f"Can't start Ollama's {args.model}: {e}", file=sys.stderr)
        return 2
    packages = evalset.load(split=args.split)
    outcomes = devrun.run(packages, llm, embedder, args.limit)
    text = devrun.report(outcomes, packages, f"ollama/{args.model}")
    print(text)
    if args.out:
        args.out.write_text(text + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
