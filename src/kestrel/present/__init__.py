"""The presentation copilot, stages 1-2 (docs/presentation-copilot-design.md, decision 36).

`kestrel present prep` writes a cue sheet from a dataset and a brief; `kestrel present live` answers typed
questions with private cards in the console. Every answer comes from a stored tool result; the confidence label
is written by code; weak evidence says "needs checking".

Opt-in by its own command. Nothing here is imported by the default agent, which stays byte for byte what it was
(fingerprint 8a8174d8f17d; `--tools data` keeps its own), pinned by tests/test_present.py. The mode has one
fingerprint of its own for both stages, so a sheet made by one version isn't read by another.

Built offline (owner, 2026-12-01): measured and shipped only after the data-rca PASS. Needs the data extra.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any

SHEET_VERSION = "sheet-1"
BRIEF_FORMAT = "brief-1: YAML header (metric, period_a, period_b, dimensions), '- C<n>:' claims, 8,000 characters"
PACK_RECIPE = (
    "pack-1: describe_dataset; compare_periods; decompose_change per dimension and price_volume_mix; "
    "detect_anomalies on period_b (by product when it is a dimension)"
)
SLOT_RULES = (
    "slots-1: cause and noise always; red herring = the low-labelled product with the largest dip in "
    "detect_anomalies, else the most negative low-labelled product contribution; one per claim; the model up to 7"
)
MAX_MODEL_QUESTIONS = 7
PREP_STEPS = 10
PREP_TOOL_BUDGET = 8
LIVE_STEPS = 8
LIVE_TIMEOUT = 45.0
MATCHER_VERSION = "overlap-1"
MATCH_THRESHOLD = 0.5
MATCH_LEAD = 0.15


class PresentError(Exception):
    """A refusal the user reads (no secret, no path beyond the user's own arguments)."""


def fingerprint(provider: str, model: str) -> dict[str, Any]:
    """Everything that shapes a card (design section 6). Not the dataset, the brief or the questions."""
    from kestrel import llm as llm_module
    from kestrel.agent import MAX_CONTEXT_TOKENS
    from kestrel.data.tools import describe as data_describe
    from kestrel.permissions import RULES_VERSION
    from kestrel.present import cards
    from kestrel.present.model import LIVE_PROMPT, PREP_PROMPT, PROPOSE
    from kestrel.present.profile import EvidenceStore, build_registry, describe

    def h(text: str) -> str:
        return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]

    registry = build_registry(EvidenceStore(Path("."), "P"), Path("."))  # no call is made: schemas only
    parts: dict[str, Any] = {
        "provider": provider,
        "model": model,
        "max_context_tokens": MAX_CONTEXT_TOKENS,
        "request_timeout_s": float(os.getenv("KESTREL_REQUEST_TIMEOUT", llm_module.REQUEST_TIMEOUT)),
        "sampling": "provider default (no temperature or seed sent)",
        "approval_rules": RULES_VERSION,
        "prompts": {"prep": h(PREP_PROMPT), "propose": h(PROPOSE), "live": h(LIVE_PROMPT)},
        "profile": describe(registry),
        "present": {
            "sheet": SHEET_VERSION,
            "brief": BRIEF_FORMAT,
            "pack": PACK_RECIPE,
            "slots": SLOT_RULES,
            "card": cards.CARD_FORMAT,
            "number_check": cards.NUMBER_CHECK,
            "noise_z": cards.NOISE_Z,
            "matcher": {"version": MATCHER_VERSION, "threshold": MATCH_THRESHOLD, "lead": MATCH_LEAD},
            "limits": {
                "prep_steps": PREP_STEPS,
                "prep_tool_calls": PREP_TOOL_BUDGET,
                "model_questions": MAX_MODEL_QUESTIONS,
                "live_steps": LIVE_STEPS,
                "live_timeout_s": LIVE_TIMEOUT,
            },
        },
        "data": data_describe(),
    }
    parts["sha"] = hashlib.sha256(json.dumps(parts, sort_keys=True).encode("utf-8")).hexdigest()[:12]
    return parts


def listen_fingerprint(
    stt_model: str, detector_model: str | None, detector_digest: str | None, voice: str | None = None
) -> dict[str, Any]:
    """Stage 3's own fingerprint (design 8.6): what shapes a spoken card. Stages 1-2's fingerprint doesn't change,
    so prep's sheets stay valid; results record both. voice is set only with --speak (stage 4)."""
    from kestrel.present import detect, listen, speak
    from kestrel.wake import talk
    from kestrel.wake.transcribe import TALK_MODELS

    sha, size = TALK_MODELS[stt_model]
    parts: dict[str, Any] = {
        "listen": listen.LISTEN_VERSION,
        "stt": {"model": stt_model, "sha256": sha, "bytes": size},
        "segments": listen.segment_settings() | {"speech_margin": talk.SPEECH_MARGIN, "chunk_s": talk.CHUNK_S},
        "guard": {
            "min_speech_s": talk.MIN_SPEECH_S,
            "min_confidence": talk.DEFAULT_MIN_CONFIDENCE,
            "fillers": hashlib.sha256(repr(sorted(talk.FILLERS)).encode()).hexdigest()[:12],
        },
        "detector": detect.describe(detector_model, detector_digest),
        "heard_card": {"label": listen.HEARD, "no_match": listen.NO_PREPARED, "card": cards_format()},
        "speak": speak.describe(voice) if voice is not None else None,
    }
    parts["sha"] = hashlib.sha256(json.dumps(parts, sort_keys=True).encode("utf-8")).hexdigest()[:12]
    return parts


def cards_format() -> str:
    from kestrel.present import cards

    return cards.CARD_FORMAT
