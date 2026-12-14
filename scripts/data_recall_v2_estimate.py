"""Data recall v2 (docs/data-recall-v2-design.md, known issue #106): the recall gain on DEV seeds only.

    uv run --no-sync python scripts/data_recall_v2_estimate.py [N_SEEDS] [--json OUT]

Reads calibration.DEV (1-1000 per scenario; never a held-out or task seed) through calibration.collect: the analysis
code the tools run, on the generator's rows, no model, no network (~14 minutes for all 1000).

v1 (frozen, decision 35): analysis.label with CUTOFFS; every candidate is low when |z_total| < 2.0.
v2 (proposal): v1 unchanged; in addition, when |z_total| < CUTOFFS.z_total, a candidate is a separate finding
("total within noise; <candidate> moved sharply") if |z| >= Z, consistency >= C and share >= S, and, with `single`,
only if it is the only candidate of its decomposition that passes.

Per grid point: recall per scenario (datasets whose planted cause is v1 medium/high, vs v1 medium/high or a v2
finding); the finding's precision, P(planted cause | finding) on the cause dimensions as calibration counts them; and
no-change datasets with any v2 finding, and with any v1 medium/high or v2 finding.
"""

from __future__ import annotations

import argparse
import itertools
import json
import time
from collections import defaultdict
from pathlib import Path
from typing import Any

from kestrel.data import analysis as an
from kestrel.data import calibration as cal
from kestrel.data import generator as gen

GRID = {"Z": (3.0, 4.0, 5.0, 6.0, 8.0), "C": (0.5, 0.75, 1.0), "S": (0.0, 0.5), "single": (False, True)}
PROPOSED = {"Z": 5.0, "C": 0.75, "S": 0.5, "single": True}


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("n", nargs="?", type=int, default=1000, help="dev seeds per scenario (at most 1000)")
    parser.add_argument("--json", type=Path, help="write every grid point's numbers here")
    args = parser.parse_args()
    seeds = list(cal.DEV)[: args.n]
    assert seeds and max(seeds) <= max(cal.DEV), "dev seeds only"
    t0 = time.time()
    rows = cal.collect(gen.SCENARIOS, seeds)
    print(
        f"{len(rows)} candidates from {len(seeds)} dev seeds x {len(gen.SCENARIOS)} scenarios "
        f"({time.time() - t0:.0f} s)"
    )
    cut = an.CUTOFFS
    planted = [s for s in gen.SCENARIOS if s != "no-change"]

    def v1(r: cal.Row) -> str:
        return an.label(r.z_total, r.share, r.z, r.consistency, cut)

    decompositions: dict[tuple[str, int, str], list[cal.Row]] = defaultdict(list)
    for r in rows:
        decompositions[(r.scenario, r.seed, r.decomposition)].append(r)
    shown: dict[str, set[int]] = defaultdict(set)
    for r in rows:
        if r.scenario in planted and r.cause and v1(r) in ("medium", "high"):
            shown[r.scenario].add(r.seed)
    nc_v1 = {r.seed for r in rows if r.scenario == "no-change" and v1(r) in ("medium", "high")}

    def findings(z: float, c: float, s: float, single: bool) -> list[cal.Row]:
        out: list[cal.Row] = []
        for dec in decompositions.values():
            if dec[0].z_total is None or abs(dec[0].z_total) >= cut.z_total:
                continue
            ok = [r for r in dec if r.z is not None and abs(r.z) >= z and r.consistency >= c and r.share >= s]
            if not single or len(ok) == 1:
                out += ok
        return out

    grid: list[dict[str, Any]] = []
    for z, c, s, single in itertools.product(*GRID.values()):
        found = findings(z, c, s, single)
        on_planted = [r for r in found if r.scenario in planted]
        nc_v2 = {r.seed for r in found if r.scenario == "no-change"}
        gain = {sc: len({r.seed for r in on_planted if r.scenario == sc and r.cause} - shown[sc]) for sc in planted}
        grid.append(
            {
                "Z": z,
                "C": c,
                "S": s,
                "single": single,
                "gain": gain,
                "precision": [sum(r.cause for r in on_planted), len(on_planted)],
                "no_change_v2": len(nc_v2),
                "no_change_any": len(nc_v1 | nc_v2),
            }
        )
    n = len(seeds)
    print(f"v1: cause shown {dict((sc, len(shown[sc])) for sc in planted)} of {n}; no-change any {len(nc_v1)}")
    for g in grid:
        k, m = g["precision"]
        ok = m and k / m >= 0.90 and g["no_change_any"] <= 0.05 * n
        mark = " <- proposed" if all(g[key] == v for key, v in PROPOSED.items()) else ""
        print(
            f"{'ok ' if ok else '   '}Z {g['Z']:g} C {g['C']:g} S {g['S']:g} single {g['single']!s:5}: "
            f"gain {g['gain']}; "
            f"precision {k}/{m}; no-change v2 {g['no_change_v2']}, any {g['no_change_any']}{mark}"
        )
    if args.json:
        args.json.write_text(
            json.dumps(
                {"seeds": n, "v1": {sc: len(shown[sc]) for sc in planted}, "v1_no_change": len(nc_v1), "grid": grid},
                indent=1,
            ),
            encoding="utf-8",
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
