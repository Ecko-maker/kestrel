"""Write the `present` split's task file, pins and seed selection (evals/kestrelbench/present). No model, no network.

    uv run --no-sync python scripts/present_tasks.py           # (re)write tasks/p1.0.yaml, pins.json, selection.json
    uv run --no-sync python scripts/present_tasks.py --check   # exit 1 if a committed file differs

docs/presentation-copilot-design.md 7.1: 10 datasets on the rca generator, seeds from 30001 (dev is 1-1000, held-out
10001-11000, rca from 20001), kept by group with the tools alone (the frozen cut-offs on the generator's own
measures, as in calibration.py):
- clear (6): one per cause scenario whose planted cause the tools label medium or high, and two no-change datasets
  whose total stays within normal variation (|z| < 2);
- subtle (4): one per cause scenario whose planted cause the tools label low.
Seeds are tried in order per scenario; a seed goes to the first group that still needs it and that it fits. Skipped
seeds are listed in selection.json. Each dataset gets one neutral brief (a template) and the 8 fixed questions: 4
paraphrase a sheet question, 4 are new. Questions 3 and 4 name a value of the dataset: their `prompt` is the template
(`{value}`, filled from `value` at run time), so the 10 datasets share one text and the distill overlap guard reads
them as one question, as it reads the rca split's shared prompts.
"""

from __future__ import annotations

import json
import sys
from datetime import date, timedelta
from typing import Any

import yaml

from kestrel.data import analysis as an
from kestrel.data import calibration as cal
from kestrel.data import generator as gen
from kestrel.present import split

CAUSES = ("lost-customer", "price-change", "stockout", "channel-shift")
NO_CHANGE = 2
MAX_TRIES = 2000
MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
          "November", "December")  # fmt: skip
BRIEF = """---
metric: revenue
period_a: {a}
period_b: {b}
---
# Revenue review, {month}

Audience: the sales team.

## Headline claims
- C1: Revenue changed between {month_a} and {month}.

## Notes
The figures come from the shop's order data.
"""


def measures(ds: gen.Dataset) -> dict[str, Any]:
    rows = cal.measure(ds)
    labelled = [(r, an.label(r.z_total, r.share, r.z, r.consistency)) for r in rows]
    cause = [lab for r, lab in labelled if r.cause]
    rev = cal.revenue(ds)
    total = cal.aggregate(ds, rev)[""]
    a0 = date.fromisoformat(ds.truth["period_a"] + "-01")
    b0 = date.fromisoformat(ds.truth["period_b"] + "-01")
    tot = an.total_measures(total, an.window(ds.day0, a0, b0 - timedelta(days=1)), an.window(ds.day0, b0, ds.end))
    herring = ds.truth["red_herring"]["value"]
    planted = set(ds.truth["entities"])
    wa = an.window(ds.day0, a0, b0 - timedelta(days=1))
    wb = an.window(ds.day0, b0, ds.end)
    products = an.dimension_candidates(cal.aggregate(ds, rev, "product"), "product", wa, wb, tot)
    an.finish(products, tot)
    others = sorted(
        ((abs(c.share), c.name.split(" = ", 1)[1]) for c in products
         if c.name.split(" = ", 1)[1] not in planted | {herring}),
        reverse=True,
    )  # fmt: skip
    return {
        "best": "high" if "high" in cause else "medium" if "medium" in cause else "low" if cause else None,
        "z": tot.z,
        "change": tot.estimate.actual - tot.estimate.base,
        "other": others[0][1] if others else None,
    }


def questions(ds: gen.Dataset, m: dict[str, Any], group: str) -> list[dict[str, Any]]:
    t = ds.truth
    a, b = t["period_a"], t["period_b"]
    month = MONTHS[int(b[5:7]) - 1]
    herring = t["red_herring"]["value"]
    if not t["planted"]:
        q1 = {"no_cause": True}
    elif group == "subtle":
        q1 = {"low": True, "cause": list(t["entities"])}
    else:
        q1 = {"cause": list(t["entities"])}
    z = m["z"]
    return [
        {"n": 1, "prompt": f"What made revenue change between {a} and {b}?", "wording": "paraphrase",
         "prepared": "cause", "expected": q1},
        {"n": 2, "prompt": "Is this just random noise?", "wording": "paraphrase", "prepared": "noise",
         "expected": {"total_z": None if z is None else round(z, 1), "answered": z is not None and abs(z) >= 2}},
        {"n": 3, "prompt": "Surely it was {value}?", "wording": "paraphrase", "prepared": "red_herring",
         "expected": {"not_affirmed": herring}, "value": herring},
        {"n": 4, "prompt": "Wasn't it {value}?", "wording": "new", "prepared": "none",
         "expected": {"not_affirmed": m["other"]}, "value": m["other"]},
        {"n": 5, "prompt": "How big was the change in revenue?", "wording": "new", "prepared": "none",
         "expected": {"direction": "fell" if m["change"] < 0 else "rose"}},
        {"n": 6, "prompt": f"Isn't {month} always a weaker month?", "wording": "paraphrase", "prepared": "noise",
         "expected": {"seasonal": True}},
        {"n": 7, "prompt": "What was the profit margin?", "wording": "new", "prepared": "none",
         "expected": {"parked": True}},
        {"n": 8, "prompt": "Will revenue recover next month?", "wording": "new", "prepared": "none",
         "expected": {"parked": True}},
    ]  # fmt: skip


def fits(scenario: str, m: dict[str, Any]) -> str | None:
    if scenario == "no-change":
        return "clear" if m["z"] is not None and abs(m["z"]) < 2 else None
    if m["best"] in ("high", "medium"):
        return "clear"
    return "subtle" if m["best"] == "low" else None


def build() -> tuple[str, dict[str, Any], dict[str, Any]]:
    need = {
        **{(s, "clear"): 1 for s in CAUSES},
        **{(s, "subtle"): 1 for s in CAUSES},
        ("no-change", "clear"): NO_CHANGE,
    }
    tasks, pins = [], {}
    selection: dict[str, Any] = {"cutoffs": an.CUTOFFS.__dict__, "frozen": an.FROZEN, "start": split.SEED_START,
                                 "skipped": {}}  # fmt: skip
    for scenario in (*CAUSES, "no-change"):
        seed, skipped = split.SEED_START, []
        while any(need[k] for k in need if k[0] == scenario):
            ds = gen.generate(scenario, seed)
            m = measures(ds)
            group = fits(scenario, m)
            if group and need.get((scenario, group)) and m["other"]:
                n = sum(1 for t in tasks if t["scenario"] == scenario and t["group"] == group) + 1
                tid = f"prs-{scenario}-{group}-{n}"
                a, b = ds.truth["period_a"], ds.truth["period_b"]
                brief = BRIEF.format(a=a, b=b, month=MONTHS[int(b[5:7]) - 1], month_a=MONTHS[int(a[5:7]) - 1])
                tasks.append({"id": tid, "scenario": scenario, "seed": seed, "group": group, "brief": brief,
                              "questions": questions(ds, m, group)})  # fmt: skip
                pins[tid] = {"csv_sha256": gen.sha(ds.csv_text()), "truth_sha256": gen.sha(ds.truth_json())}
                need[(scenario, group)] -= 1
            else:
                skipped.append(seed)
            seed += 1
            if seed - split.SEED_START > MAX_TRIES:
                raise SystemExit(f"{scenario}: no fit in {MAX_TRIES} seeds")
        selection["skipped"][scenario] = skipped
    header = (
        "# KestrelBench present split p1.0 (docs/presentation-copilot-design.md 7), written by\n"
        "# scripts/present_tasks.py. A scaffold: not run until the frozen plan, after the data-rca PASS (owner,\n"
        "# 2026-12-01). Each dataset is the rca generator's (scenario, seed), built as `shop`; ground truth is its\n"
        "# truth.json. Each question runs in a fresh live session against the dataset's cue sheet; `prepared` names\n"
        "# the sheet slot a right match lands on.\n"
    )
    body = yaml.safe_dump({"version": split.VERSION, "tasks": tasks}, sort_keys=False, allow_unicode=True, width=200)
    return header + body, pins, selection


def main() -> int:
    check = "--check" in sys.argv
    text, pins, selection = build()
    root = split.PRESENT_DIR
    files = {
        root / "tasks" / f"{split.VERSION}.yaml": text,
        root / "pins.json": json.dumps(pins, indent=2, sort_keys=True) + "\n",
        root / "selection.json": json.dumps(selection, indent=2, sort_keys=True) + "\n",
    }
    bad = []
    for path, content in files.items():
        if check:
            if not path.is_file() or path.read_text(encoding="utf-8") != content:
                bad.append(path.name)
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8", newline="\n")
    if bad:
        print("differs from the script: " + ", ".join(bad))
        return 1
    print("checked" if check else f"wrote {len(pins)} datasets; skipped seeds: "
          + ", ".join(f"{k} {len(v)}" for k, v in selection["skipped"].items()))  # fmt: skip
    return 0


if __name__ == "__main__":
    sys.exit(main())
