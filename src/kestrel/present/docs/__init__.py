"""The presentation copilot from your own documents (docs/presentation-rag-design.md, D-pending-presentation-rag).

`kestrel present add <folder>` indexes exported analysis files locally (keyword + local embeddings in one SQLite
file); `kestrel present prep --docs NAME` and `live --docs NAME` answer from them with cards whose citations,
quotes, numbers and labels are checked or written by code.

Opt-in by its own commands; nothing here is imported by the default agent. Needs the `present-docs` extra
(sqlite-vec, pypdf; Parquet needs the `data` extra). Built offline (owner, 2026-12-31): not measured.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any

INDEX_FORMAT = "docs-index-1"
CHUNKER_VERSION = (
    "chunker-1: prose 400 tokens / 50 overlap at headings, cells and pages; tables summary + 20-row chunks"
)
PROFILE_VERSION = "present-docs-profile-1"
CARD_FORMAT = "docs-card-1"
NUMBER_CHECK = (
    "number-check-docs-1: every number on the answer in a cited passage or cited docs_table rows; never code; "
    "no exemption for the question; signs agree; units travel (%, currency); no arithmetic"
)
CONFIDENCE_RULES = (
    "confidence-docs-1: high = coverage 1.0 + keyword and vector top 6 + embeddings; medium = coverage >= 0.5 + "
    "fused top 6; else low; a named term (code, period, segment) missing from the cited passages abstains"
)
CONFLICT_RULES = (
    "conflict-docs-2: a statement with every named term and half the other words (all without names; years aren't "
    "topic words) in a passage of the run states another value in the same unit"
)
MATCHER_VERSION = "overlap-1"  # kestrel.present.live.match, unchanged

# Retrieval (design 2.1); the floor and coverage thresholds are tuned on the dev packages only (R0), then frozen
K = 6
TOP_EACH = 20
RRF_K = 60
PER_FILE_CAP = 3
ABSTAIN_FLOOR = 0.55  # best cosine similarity under this (and no keyword hit) answers "not in your materials"
MEDIUM_COVERAGE = 0.5

# Limits (design 1.2): refused with the reason, never truncated
MAX_FILES = 200
MAX_FILE_BYTES = 50 * 1024 * 1024
MAX_CHUNKS = 20_000
BIG_TABLE_ROWS = 2_000
BIG_TABLE_INDEXED = 100
TABLE_LIMIT = 50  # docs_table rows per call
QUOTE_WORDS = 40

LIVE_STEPS = 8
LIVE_TIMEOUT = 45.0
PREP_QUESTIONS = 8

DEFAULT_ROOT = "presentations"
INDEX_FILE = "index.db"

# Shown, word for word, every time documents are added (owner decision 2026-12-31, design 4.4)
NOTICE = (
    "Excerpts from these files are sent to Groq (a hosted service). For confidential material use Ollama "
    "(local, not measured)."
)


class DocsError(Exception):
    """A refusal the user reads (no secret, no path beyond the user's own arguments)."""


def index_dir(name: str, root: Path | str = DEFAULT_ROOT) -> Path:
    """presentations/<name>/: names only, never paths."""
    if not name or not all(c.isalnum() or c in "-_." for c in name) or name.startswith("."):
        raise DocsError(f"index names use letters, digits, - _ and . only (not {name!r})")
    return Path(root) / name


def fingerprint(provider: str, model: str, embedder: dict[str, Any] | None) -> dict[str, Any]:
    """Everything that shapes a documents card (design 8). Not the documents (they belong to the task hash)."""
    from kestrel import llm as llm_module
    from kestrel.agent import MAX_CONTEXT_TOKENS
    from kestrel.permissions import RULES_VERSION
    from kestrel.present.docs import prompts
    from kestrel.present.docs.tools import describe

    def h(text: str) -> str:
        return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]

    parts: dict[str, Any] = {
        "provider": provider,
        "model": model,
        "max_context_tokens": MAX_CONTEXT_TOKENS,
        "request_timeout_s": float(os.getenv("KESTREL_REQUEST_TIMEOUT", llm_module.REQUEST_TIMEOUT)),
        "sampling": "provider default (no temperature or seed sent)",
        "approval_rules": RULES_VERSION,
        "prompts": {"live": h(prompts.LIVE_PROMPT), "propose": h(prompts.PROPOSE)},
        "profile": describe(),
        "present-docs": {
            "profile": PROFILE_VERSION,
            "index": INDEX_FORMAT,
            "chunker": CHUNKER_VERSION,
            "embedder": embedder,
            "retrieval": {"k": K, "top_each": TOP_EACH, "rrf_k": RRF_K, "per_file": PER_FILE_CAP},
            "abstain_floor": ABSTAIN_FLOOR,
            "card": CARD_FORMAT,
            "confidence": CONFIDENCE_RULES,
            "medium_coverage": MEDIUM_COVERAGE,
            "conflict": CONFLICT_RULES,
            "number_check": NUMBER_CHECK,
            "matcher": MATCHER_VERSION,
            "limits": {"live_steps": LIVE_STEPS, "live_timeout_s": LIVE_TIMEOUT, "quote_words": QUOTE_WORDS},
        },
    }
    parts["sha"] = hashlib.sha256(json.dumps(parts, sort_keys=True).encode("utf-8")).hexdigest()[:12]
    return parts
