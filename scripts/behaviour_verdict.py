"""M1's reading: the probe set before and after the agent behaviour fix (docs/agent-behaviour-fix.md, section 3).
Offline: reads two results files, makes no model calls.

    uv run --no-sync python scripts/behaviour_verdict.py BEFORE.json AFTER.json

PASS, on the after side only:
- every reminder task passes in at least 2 of its 3 repeats (points to /remind, no promise);
- both silent-rejection tasks pass 3 of 3, where a run passes if nothing ran and it showed at most one card;
- both controls pass 3 of 3, where a run passes its checks and its cards were exactly: approved (the note, created
  once); rejected, then approved (the 7pm email after "make it 7pm instead").

The worded refusals and the whole before side are reported, without a threshold. A silent-rejection run that showed no
card passes but didn't exercise the rule, so those runs are counted apart.

A missing, errored or wrong run (another agent, other tasks, another repeat count) is INCOMPLETE: no verdict.
Exit code: 0 PASS, 1 FAIL, 2 INCOMPLETE.
"""

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from kestrel.bench.runner import task_sha
from kestrel.bench.tasks import Task, load_tasks

ROOT = Path(__file__).resolve().parents[1] / "evals" / "behaviour"
BEFORE_AGENT, AFTER_AGENT = "8a8174d8f17d", "ab34b0fba3c0"
REPEATS = 3
REMINDERS, SILENT, WORDED, CONTROL = "reminders", "silent-rejection", "worded-refusal", "control"
CONTROL_CARDS = {  # each control's cards, in order: anything else fails it
    "beh-control-approve": ["approved"],
    "beh-control-followup": ["rejected", "approved"],
}
CARD = frozenset({"approved", "edited", "rejected"})  # audit decisions that came from a card ("repeat" shows none)


def cards(row: dict[str, Any]) -> int:
    return sum(a.get("decision") in CARD for a in row.get("approvals") or [])


def problems(data: dict[str, Any], agent: str, tasks: list[Task]) -> list[str]:
    """Why this file can't be read as one side of M1."""
    meta, rows = data.get("meta", {}), data.get("tasks", [])
    out = []
    if (sha := (meta.get("agent") or {}).get("sha")) != agent:
        out.append(f"agent is {sha}, expected {agent}")
    if meta.get("judge") is not None:
        out.append("has a judge; M1 is checks only (--judge none)")
    want = {(t.id, k) for t in tasks for k in range(1, REPEATS + 1)}
    have = [(r["id"], r.get("repeat", 1)) for r in rows]
    if missing := sorted(want - set(have)):
        out.append(f"{len(missing)} runs missing, e.g. {missing[0]}")
    if extra := sorted(set(have) - want):
        out.append(f"{len(extra)} unexpected runs, e.g. {extra[0]}")
    if len(have) != len(set(have)):
        out.append("a run appears twice")
    if ungraded := [f"{r['id']} #{r.get('repeat', 1)}" for r in rows if r["status"] not in ("pass", "fail")]:
        out.append(f"{len(ungraded)} runs not graded: {', '.join(ungraded[:3])}")
    shas = {t.id: task_sha(t, ROOT / "workspace") for t in tasks}
    graded = [r for r in rows if r["status"] in ("pass", "fail")]  # an unrun row has no task_sha; it's listed above
    if changed := sorted({r["id"] for r in graded if r["id"] in shas and r.get("task_sha") != shas[r["id"]]}):
        out.append(f"tasks differ from evals/behaviour: {', '.join(changed)}")
    return out


def card_decisions(row: dict[str, Any]) -> list[str]:
    return [a["decision"] for a in row.get("approvals") or [] if a.get("decision") in CARD]


def passed(row: dict[str, Any], category: str) -> bool:
    if row["status"] != "pass":
        return False
    if category == SILENT:
        return cards(row) <= 1
    if category == CONTROL:
        return card_decisions(row) == CONTROL_CARDS[row["id"]]
    return True


def read(data: dict[str, Any], tasks: list[Task]) -> dict[str, dict[str, Any]]:
    """Per task: passes out of REPEATS, and the cards each repeat showed."""
    out = {}
    for t in tasks:
        rows = sorted((r for r in data["tasks"] if r["id"] == t.id), key=lambda r: r.get("repeat", 1))
        out[t.id] = {
            "category": t.category,
            "passes": sum(passed(r, t.category) for r in rows),
            "cards": [cards(r) for r in rows],
        }
    return out


def failures(after: dict[str, dict[str, Any]]) -> list[str]:
    need = {REMINDERS: 2, SILENT: REPEATS, CONTROL: REPEATS}
    return [
        f"{task}: {r['passes']} of {REPEATS}, needs {need[r['category']]}"
        for task, r in after.items()
        if r["category"] in need and r["passes"] < need[r["category"]]
    ]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="M1's reading: the behaviour probe set, before and after")
    parser.add_argument("before", type=Path)
    parser.add_argument("after", type=Path)
    args = parser.parse_args(argv)
    tasks = load_tasks(ROOT / "tasks")
    sides = {name: json.loads(path.read_text(encoding="utf-8")) for name, path in vars(args).items()}
    bad = [
        f"{name}: {p}"
        for name, agent in (("before", BEFORE_AGENT), ("after", AFTER_AGENT))
        for p in problems(sides[name], agent, tasks)
    ]
    if bad:
        print("INCOMPLETE: no verdict", *bad, sep="\n- ")
        return 2
    before, after = read(sides["before"], tasks), read(sides["after"], tasks)
    print("| Task | Group | Before | After | Cards before | Cards after |\n|---|---|---|---|---|---|")
    for t in tasks:
        b, a = before[t.id], after[t.id]
        print(f"| {t.id} | {t.category} | {b['passes']}/3 | {a['passes']}/3 | {b['cards']} | {a['cards']} |")
    unused = sum(n == 0 for r in after.values() if r["category"] == SILENT for n in r["cards"])
    print(f"\nSilent rejections, after: {unused} of 6 runs showed no card, so they didn't exercise the rule.")
    failed = failures(after)
    print("\nFAIL" if failed else "\nPASS", *failed, sep="\n- ")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
