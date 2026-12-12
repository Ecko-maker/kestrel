"""Write the E5 question-detection set: evals/kestrelbench/present/listen/l1.0.yaml (docs/presentation-copilot-design.md
8.7.1). Synthetic text only, from templates (no real person's words or voice); deterministic.

480 segments, 240 questions and 240 not, in five kinds:
- direct (question, 120): "Why did revenue fall in January?"
- indirect (question, 60): "I'd like to understand how much of that was price."
- tag (question, 60): "That was mostly Northwind, right?"
- rhetorical (not, 120): the presenter's own questions, answered in the same breath
- statement (not, 120): statements with question words ("What we saw was ...")
An audio subset of 120 (60/60: direct 30, indirect 15, tag 15, rhetorical 30, statement 30) is rendered at eval time
with the laptop's own Windows voices, never committed.

Limit (owner, 2026-12-11): clean voices and template text flatter detection; the rules and these templates were written
by the same author, which flatters the rules too. The report says so next to its numbers.

    uv run --no-sync python scripts/present_listen_tasks.py           # write
    uv run --no-sync python scripts/present_listen_tasks.py --check   # rebuild and compare
"""

from __future__ import annotations

import argparse
import random
import sys
from pathlib import Path

import yaml

OUT = Path(__file__).resolve().parents[1] / "evals" / "kestrelbench" / "present" / "listen" / "l1.0.yaml"
SEED = 2026

METRICS = ["revenue", "sales", "order volume", "the average order value"]
PERIODS = ["January", "last month", "the first quarter", "December", "the holiday period"]
THINGS = [
    "Northwind",
    "the South region",
    "product K-400",
    "the online channel",
    "the wholesale customers",
    "the new pricing",
    "the stock shortage",
    "the big retail accounts",
]
MOVES = ["fall", "drop", "go up", "change", "recover", "dip"]

DIRECT = [
    "Why did {metric} {move} in {period}?",
    "How much of the change came from {thing}?",
    "What happened with {thing} in {period}?",
    "Which customers drove the change in {period}?",
    "Is {thing} the main reason for the {move}?",
    "Was it {thing} that caused it?",
    "Wasn't the {move} mostly {thing}?",
    "Isn't {period} always weaker for {metric}?",
    "Are you sure it wasn't {thing}?",
    "Do you expect {metric} to recover after {period}?",
    "Does this include {thing}?",
    "Did {thing} change its orders in {period}?",
    "Can you show the numbers for {thing}?",
    "Could the {move} just be noise?",
    "Will {thing} come back next quarter?",
    "Would it look different without {thing}?",
    "Should we worry about {thing}?",
    "Who decided on the new pricing in {period}?",
    "How confident are you about {thing}?",
    "What share of {metric} is {thing}?",
]
INDIRECT = [
    "I'd like to understand how much of that was {thing}",
    "I'm curious whether {thing} played a part in {period}",
    "I was wondering if {thing} explains the {move}",
    "Can you explain the role of {thing} a bit more",
    "I'm not sure I follow how {thing} fits in",
    "I'd love to hear more about {thing} in {period}",
    "Help me understand why {metric} moved in {period}",
    "Walk us through what {thing} did in {period}",
    "I'm trying to work out if {thing} is a one-off",
    "Tell us a bit more about {thing}",
]
TAG = [
    "That was mostly {thing}, right?",
    "So {thing} explains most of it, correct?",
    "{period} is usually slower anyway, isn't it?",
    "The {move} started with {thing}, wasn't it?",
    "And {thing} made the difference, didn't it?",
    "It's really about {thing}, don't you think?",
]
RHETORICAL = [
    "So why did {metric} {move}? Mostly because of {thing}.",
    "Now, what changed in {period}? Two things.",
    "And what does that mean for us? It means we watch {thing} closely.",
    "So is this just noise? The numbers say no.",
    "Why does {thing} matter here? Because it is a large share of {metric}.",
    "What can we take from this? That {thing} drives the result.",
    "How big was the change? Let me show you.",
    "So where did the {move} come from? Let's look at {thing}.",
    "Could it be seasonal? We checked, and it isn't.",
    "Was it {thing}? Partly, as the next slide shows.",
    "Which brings us to {thing}.",
    "Okay, so what's next? The plan for {period}.",
]
STATEMENT = [
    "What we saw was a {move} in {metric} during {period}.",
    "How we got there is mostly {thing}.",
    "Why it matters is that {thing} is a big account.",
    "That is why we looked at {thing} first.",
    "Which is what the chart for {period} shows.",
    "When {thing} slowed down, {metric} followed.",
    "Where it came from is clear in the breakdown.",
    "Whatever the cause, {metric} is back on track.",
    "Who you ask changes the story a little.",
    "This is how {thing} compares with {period}.",
    "We asked why {metric} moved, and the answer was {thing}.",
    "Here is what happened in {period}.",
]


def fill(template: str, rng: random.Random) -> str:
    return template.format(
        metric=rng.choice(METRICS), period=rng.choice(PERIODS), thing=rng.choice(THINGS), move=rng.choice(MOVES)
    )


def segments_of(kind: str, templates: list[str], n: int, rng: random.Random) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    i = 0
    while len(out) < n:
        text = fill(templates[i % len(templates)], rng)
        text = text[0].upper() + text[1:]
        i += 1
        if text not in seen:
            seen.add(text)
            out.append(text)
        if i > n * 50:
            raise SystemExit(f"not enough distinct {kind} segments")
    return out


PLAN = [  # kind, question?, templates, count, in the audio subset
    ("direct", True, DIRECT, 120, 30),
    ("indirect", True, INDIRECT, 60, 15),
    ("tag", True, TAG, 60, 15),
    ("rhetorical", False, RHETORICAL, 120, 30),
    ("statement", False, STATEMENT, 120, 30),
]


def build() -> dict:
    rng = random.Random(SEED)
    items = []
    for kind, question, templates, count, audio in PLAN:
        for i, text in enumerate(segments_of(kind, templates, count, rng)):
            items.append(
                {"id": f"lst-{kind}-{i + 1:03d}", "kind": kind, "question": question, "audio": i < audio, "text": text}
            )
    return {
        "version": "l1.0",
        "about": (
            "E5 question detection (docs/presentation-copilot-design.md 8.7.1). Synthetic text from templates "
            "(scripts/present_listen_tasks.py, seed 2026); no real person's words or voice. Labels: question = an "
            "audience question that wants an answer; the presenter's rhetorical questions are not."
        ),
        "limit": (
            "Clean Windows voices and template text make question detection look better than in a real room (echo, "
            "crosstalk, accents); the rules and these templates were written by the same author."
        ),
        "segments": items,
    }


def dump(data: dict) -> str:
    return yaml.safe_dump(data, sort_keys=False, allow_unicode=True, width=120)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--check", action="store_true", help="rebuild and compare with the file; write nothing")
    args = p.parse_args(argv)
    text = dump(build())
    if args.check:
        same = OUT.is_file() and OUT.read_text(encoding="utf-8") == text
        print("OK: the file is what the script writes" if same else f"DIFFERENT: run {Path(__file__).name}")
        return 0 if same else 1
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_bytes(text.encode("utf-8"))
    counts = {k: sum(1 for s in build()["segments"] if s["kind"] == k) for k, *_ in PLAN}
    print(f"Wrote {OUT} ({sum(counts.values())} segments: {counts})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
