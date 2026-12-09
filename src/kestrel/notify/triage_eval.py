"""Triage accuracy on synthetic emails (docs/notifications-design.md 8.4; owner decision 2026-11-13: measured on the
shipped triage, local Ollama, before stage 3 ships).

    uv run kestrel notify triage-eval [--model qwen3:4b-instruct-2507-q4_K_M] [--out evals/reports/notify-triage.md]

The set is evals/notify/triage/emails.yaml: each email has a sender profile (which rule it meets: VIP, calendar
contact, someone you've written to, unknown, bulk; Gmail's sender check passed or not), a subject and text the owner
writes, and the level the owner wants (`want`). The runner refuses while any `{{EMAIL: ...}}` marker or empty `want`
is left, and it runs **Ollama only**: there is no Groq option (that would need the owner's opt-in and an approval
line, design 8.4).

Reported, as decided before any run (no pass/fail gate: a ~60-email set can't support one):
- confusion tables of levels (want x got) for **rules alone** (what the rules leave open goes to digest) and for
  **rules + model** (the model's level, capped at the ceiling; an unusable answer is digest);
- the two errors that matter: **missed** (want push, got digest or none) and **noise** (want digest or none, got push);
- the model's unusable answers and its tokens.
It prints counts and email ids only, never an email's text or the model's words.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

import yaml

from kestrel.notify import mail
from kestrel.notify.triage import LLMTriage, Triage, TriageInput

SET = Path(__file__).resolve().parents[3] / "evals" / "notify" / "triage" / "emails.yaml"
MARKER = re.compile(r"\{\{EMAIL:[^}]*\}\}")
PROFILES = {
    "vip": {"vip": True, "authenticated": True},
    "vip_unauth": {"vip": True, "authenticated": False},
    "contact": {"contact": True, "authenticated": True},
    "written_to": {"written_to": True, "authenticated": True},
    "unknown": {"authenticated": True},
    "bulk": {"bulk": True, "authenticated": True},
}


@dataclass(frozen=True)
class Row:
    id: str
    want: str
    rules: str
    model: str
    usable: bool
    tokens: int


def load(path: Path = SET) -> list[dict]:
    return list(yaml.safe_load(path.read_text(encoding="utf-8"))["emails"])


def problems(emails: list[dict]) -> list[str]:
    found = []
    for e in emails:
        if MARKER.search(f"{e.get('subject', '')}\n{e.get('body', '')}"):
            found.append(f"{e['id']}: text not written yet")
        if e.get("want") not in mail.LEVELS:
            found.append(f"{e['id']}: want must be one of {', '.join(mail.LEVELS)}")
        if e.get("profile") not in PROFILES:
            found.append(f"{e['id']}: unknown profile {e.get('profile')!r}")
    return found


def score(emails: list[dict], triage: Triage) -> list[Row]:
    rows = []
    for e in emails:
        decision = mail.decide(mail.Facts(**PROFILES[e["profile"]]))
        rules = decision.ceiling if decision.final else mail.capped("digest", decision.ceiling)
        if decision.final:
            rows.append(Row(e["id"], e["want"], rules, rules, True, 0))
            continue
        result = triage.classify(TriageInput(e.get("sender", "someone@example.net"), e["subject"], e["body"]))
        model = mail.capped(result.level or "digest", decision.ceiling)
        rows.append(Row(e["id"], e["want"], rules, model, result.level is not None, result.tokens))
    return rows


def table(rows: list[Row], got: str) -> list[str]:
    counts = Counter((r.want, getattr(r, got)) for r in rows)
    order = list(reversed(mail.LEVELS))
    lines = ["| want \\ got | " + " | ".join(order) + " |", "|---|" + "---|" * len(order)]
    for want in order:
        lines.append(f"| {want} | " + " | ".join(str(counts[(want, g)]) for g in order) + " |")
    return lines


def errors(rows: list[Row], got: str) -> tuple[list[str], list[str]]:
    missed = [r.id for r in rows if r.want == "push" and getattr(r, got) in ("digest", "none")]
    noise = [r.id for r in rows if r.want in ("digest", "none") and getattr(r, got) == "push"]
    return missed, noise


def report(rows: list[Row], model_name: str) -> str:
    lines = [f"# Triage accuracy: {len(rows)} synthetic emails, model {model_name} (Ollama)", ""]
    for got, title in (("rules", "Rules alone"), ("model", "Rules + model")):
        missed, noise = errors(rows, got)
        exact = sum(r.want == getattr(r, got) for r in rows)
        lines += [f"## {title}", "", *table(rows, got), ""]
        lines.append(
            f"Exact: {exact} of {len(rows)}. Missed (want push, got digest or none): {len(missed)}"
            f"{' (' + ', '.join(missed) + ')' if missed else ''}. Noise (want digest or none, got push): "
            f"{len(noise)}{' (' + ', '.join(noise) + ')' if noise else ''}."
        )
        lines.append("")
    triaged = [r for r in rows if r.tokens or not r.usable]
    lines.append(
        f"Model calls: {len(triaged)}; unusable answers (counted as digest): "
        f"{sum(not r.usable for r in rows)}; tokens: {sum(r.tokens for r in rows):,}."
    )
    lines.append("Reported, not gated (decided before any run, design 8.4).")
    return "\n".join(lines)


def main(model: str | None = None, out: str | None = None, path: Path = SET) -> int:
    emails = load(path)
    found = problems(emails)
    if found:
        print(f"Refused: the triage set isn't ready ({len(found)} problem(s)); first: {found[0]}")
        return 2
    triage = LLMTriage("ollama", model)
    text = report(score(emails, triage), triage.model)
    print(text)
    if out:
        Path(out).write_text(text + "\n", encoding="utf-8")
    return 0
