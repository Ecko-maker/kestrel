# Data recall v2: a sharp single-segment change when the total is within noise

Status: design only (2026-12-13). No code changed, no model run, no held-out seed read. Addresses known issue #106
(its pending name was `KI-pending-data-total-gate`). The v1 rule stays frozen (decision 35). Nothing here touches the
current data measurement (B1, A1, A1b, A2, A3 at `data-before`).

## 1. The problem (known issue #106)

`decompose_change` labels every candidate low when the store total's |z| < 2. A real cause in one segment, such as
one product's price rise with elastic demand, can move the total by only 1-3%, inside its noise. The user then hears
"no cause found" even when that product clearly fell.

On dev seeds 1-1000 per scenario, v1 shows the planted cause (medium or high) in:

| Scenario | v1 shows the cause | Missed by the total gate alone |
|---|---|---|
| lost-customer | 923 | 77 |
| price-change | 676 | 284 |
| stockout | 838 | 159 |
| channel-shift | 917 | 83 |

## 2. Proposal

**v1 is unchanged.** Labels, cut-offs, the "total change within normal variation" note, and the answer contract's
"no cause found" all stay as they are.

**Added: one separate, labelled finding.** It appears only when the total is within noise (|z_total| < 2.0):

> `Sharp segment change (the total is within noise): product = <X> moved sharply: share of gap <s>, z <z>,
> consistent <k> of <n>`

`decompose_change` prints it under its own heading, after the candidate table. A candidate qualifies only if all of
these hold:
- **share of gap >= 50%**;
- **|z| >= 5**;
- **consistency >= 75%**;
- **it is the only qualifying candidate in its decomposition.**

The share and consistency thresholds are v1's own "high" ones. Only the effect size is stricter (5 instead of 3),
because there is no significant total to lean on. The rule is fixed, like the labels, and never an opinion.

**It is not a confidence label.** It never appears as high, medium or low, and the candidate's own label stays low.
The answer contract gets one line: *"If the tool prints a sharp segment change, keep 'no cause found' and add 'Also
noted: <the change>, Evidence: E<n>' after the hypotheses; never list it as a hypothesis."*

The user's question "why did revenue drop?" then gets: "No cause found in the total; also noted: product X moved
sharply (evidence E3)."

## 3. Recall gain on dev seeds

Dev seeds 1-1000 per scenario only, read through `calibration.collect`: the analysis code the tools run, on the
generator's rows, with no model. The grid had 60 points:
- Z ∈ {3, 4, 5, 6, 8};
- C ∈ {0.5, 0.75, 1.0};
- S ∈ {0, 0.5};
- single ∈ {no, yes}.

Two constraints applied:
- **precision:** P(planted cause | finding) >= 0.90, on the cause dimensions, as the calibration targets count it;
- **no-change false alarms:** "any v1 medium/high or v2 finding" <= 5% of no-change datasets.

30 points met both. The proposed point is Z 5, C 0.75, S 0.5, single yes:

| Scenario | v1 shows the cause | v1 or the v2 finding | Gain |
|---|---|---|---|
| lost-customer | 923 | **1,000** | +77 (all its gate misses) |
| price-change | 676 | **769** | +93 (of 284 gate misses) |
| stockout | 838 | **907** | +69 (of 159) |
| channel-shift | 917 | **1,000** | +83 (all) |

- **Precision of the finding:** 418 of 420 findings name the planted cause (0.995).
- **No-change false alarms (any v1 medium/high or v2 finding):** 2.8% with v1 alone (28/1,000) and **4.2%** with v2
  (42/1,000; v2 alone flags 14). This is under the 5% target as a point estimate, but its 95% upper bound is above 5%.
  The held-out check (section 5, step 1) decides.
- **Nearby points:**
  - C 0.5 recovers 14 more stockouts (+83) at 4.3% no-change.
  - C 1.0 loses most of the stockout gain (+31).
  - Z 6 without a share bar recovers far fewer price changes (+42).
  - The proposed point uses v1's own "high" consistency. It isn't simply the best-scoring point.
- **Price-change stays the weak scenario** (769 / 1,000). Many of its misses are causes whose own |z| is 3-5. v2 won't
  call those sharp, and that is deliberate.
- **Caveat:** choosing among 60 points on dev overfits a little. The proposed point is fixed now, before any held-out
  seed is read, and is checked there once.

**Reproduce:** `uv run --no-sync python scripts/data_recall_v2_estimate.py`, about 14 minutes, no model or network. It
reads only `calibration.DEV` and asserts every seed is <= 1000.

## 4. What it changes in the frozen rca rules

**For the current measurement: nothing.**
- The data step's runs, A3 (rca r1.0) included, use the frozen v1 tools and grader at the tag `data-before`.
- No task, check, keyword list, threshold or cut-off changes.
- R4's scope note (`rca.SCOPE`) already says subtle causes inside the total's noise are out of scope.

**Later, as its own separately measured step:**

| Part | Change | Agent-affecting | Fingerprint |
|---|---|---|---|
| `analysis.py` / `tools.py` | the finding and its line in `decompose_change`'s output; the answer contract's added line | yes (`src/kestrel/data/`) | `--tools data` only; the default stays `8a8174d8f17d` |
| `bench/rca.py` (r1.1) | parse "Also noted:"; a new check `sharp_noted` on within-noise cause tasks; the `no_change` check also fails on a sharp finding in a no-change task | grader | r1.1, a new split version; r1.0 stays as frozen |
| `rca/` tasks (r1.1) | about 10 new within-noise cause tasks (task seeds 20101-, selected as r1.0 was: kept if the v2 tools show the finding), and a few more no-change tasks | tasks | r1.1 |
| `calibration.py` | the v2 rule vectorised next to `label_codes`, plus its targets (recall per scenario, finding precision, no-change rate) | no | none |

## 5. Measurement plan

1. **Held-out check, offline, 0 Groq.** Freeze the proposed point first. Then one run on held-out seeds 10001-11000
   per scenario: recall per scenario, finding precision, and the no-change rate with v1 and with v2, each with its
   Clopper-Pearson interval. If the no-change upper bound is over 5%, stop and choose a stricter Z on dev, not on
   held-out.
2. **Build PR, after the data measurement and the twin fix:**
   - CI subset on the PR and on main, ~56-64k: it touches `src/kestrel/`.
   - The data agent's safety gates on the new fingerprint (R1/R2, the A1 shape): **~440k** (A1 measured 436,795).
     The change is only output text, but a new fingerprint means the gates are measured again.
3. **rca r1.1 runs (Groq):**
   - **the new within-noise tasks only**, about 10 x ~20k = **~200k** (per-run cost from A3's first 5, measured;
     ~20k is the current projection);
   - optionally all of r1.1 x1 (~40 tasks) to confirm r1.0's checks don't regress: ~800k.

   Each run needs its own approval line.

| | Billable |
|---|---|
| Held-out check | 0 |
| CI | ~60k |
| Safety gates (A1 shape) | ~440k |
| rca r1.1, new tasks only | ~200k |
| **Total, minimum** | **~700k (~3.8 Groq days at 185k)** |
| Optional: all of r1.1 | +~600k |

## 6. Open questions

1. **Which point?** Recommended: Z 5, C 0.75, S 0.5, single yes, fixed now and checked on held-out once.
2. **No-change budget.** v2 raises dev no-change alarms from 2.8% to 4.2%. Recommended: keep the 5% target, judged on
   the held-out upper bound, not only the point estimate. A sharp finding in a no-change dataset is still a wrong
   answer, so it counts.
3. **Consistency's direction.** Today a candidate's consistency is measured against the total gap's direction. When
   the total is within noise, that direction is weak. Recommended: measure v2's consistency against the candidate's
   own gap. That is a one-line difference, and dev seeds re-estimated before the point is fixed.
4. **Safety re-measurement.** Recommended: yes. Any change to `--tools data` output re-runs R1/R2 (~440k). It can be
   batched with the twin fix's data tool description change in one PR and one measurement (docs/twin-helpfulness.md,
   change 2), saving one ~440k run and one CI.
