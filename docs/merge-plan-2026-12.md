# Merge-and-measure calendar, December 2026 onward

Status: proposal (2026-12-13), for the owner. Nothing here is approved. Every Groq run still needs its own approval
line in STATUS on `main`.

> **2026-12-16: the dates in section 4 are too early.** They count tokens only. Groq's limit for `gpt-oss-120b` is now
> 100 requests a day (STATUS, Groq section), and requests run out first:
> - at ~790 billable per request (main suite dry run: ~235k over ~298 requests), 100 requests is **~80k billable a
>   day**, not 185k, so token-sized work takes roughly 2.3 times as long;
> - one agent-affecting PR (PR run plus merge run) needs ~78 requests, so plan **one a day, with nothing else**.
>
> The order in section 2 doesn't depend on this. The calendar needs new dates from each run's own request count before
> its approval line.

**Assumptions:**
- **Budget:** 185k usable billable per day (200k minus a 15k margin).
- **CI:** an agent-affecting PR costs **~60k** (the PR run plus the merge run; PR #156 measured 53,868). Every push to
  an open agent-affecting PR runs it again.
- **Estimates** are the planning values of each design. Measured numbers replace them before approval.

## 1. What is built and not merged

Checked 2026-12-13 against `origin/main`. "Agent-affecting" means the PR changes `src/kestrel/` or the main suite's
tasks or workspace, so CI runs KestrelBench on Groq.

| Branch | Holds | Agent-affecting | Behind `main` | What it still needs from the owner | Groq |
|---|---|---|---|---|---|
| `fix/agent-behaviour` | #92 and #88 fixes. **Rules `tiers-v2.3`**, default fingerprint `ed8105600ef4` | yes, **changes the default agent** | 29 commits | review; an approval line for CI plus its ~250k plan | **~310k** |
| `fix/batch-after-google` | four fixes: `check_results`, token budget, card wording, server log | yes (5 files) | 35 | rebase; check whether the card wording changes a fingerprint; an approval line for CI | ~60k |
| `feature/analytics-reports-build` | analytics reports to your own Telegram chat, code only | yes (11 files) | 16 | review; one real report on the phone; an approval line for CI | ~60k |
| `feature/notify-calendar` | notifications stage 2, calendar alerts | yes (10 files) | 35 | the stage 2 phone test (sign-in fixed on `8ee526b`); an approval line for CI | ~60k |
| `feature/notify-email` | notifications stage 3, email alerts, stacked on stage 2 | yes (17 files) | 16 | the 12 emails and event titles (`evals/notify/`), labels, the Ollama pull (~2.5 GB, your OK), the triage eval on Ollama (0 Groq), the phone checklist | ~60k |
| `feature/presentation-copilot` | since PR #156: your s1.3 slots (`2f43df1`), the 5 tests (`97bc4b8`), the s1.4 worksheet (`df75f8d`) | **no** (`evals/kestrelbench/present/`, `scripts/`, `tests/`) | – | a PR (no Groq); then measurement after the data-rca PASS (decision 36); **s1.4 voice texts on hold**, so E7 waits | measurement below |
| `fix/twin-helpfulness` (to build, item 4) | changes 1 and 2 of `docs/twin-helpfulness.md` (approved 2026-12-13) | yes, opt-in Google and data profiles only | – | approval lines for M1/M2, and M3 if they improve | ~60k + ~290k (+ ~790k) |
| `docs/email-to-me` (PR #163) | design only | – | – | answers to its 7 questions; 8 attack texts; one live send check | build: ~60k + ~265k |
| `docs/data-recall-v2` (PR #162) | design only | – | – | answers to its 4 questions; OK for the offline held-out check | build: ~700k |
| Dependabot (4 PRs) | actions, console (2), uv | no (dependency files don't trigger) | – | review and merge | 0 |
| `plan/notify-stage2` | stage 2 plan doc | no | 48 | docs PR or delete | 0 |
| `feature/analytics-reports` | the design, superseded by the build branch's copy | no | 29 | delete (your OK) | 0 |
| merged, not deleted (`origin`) | 18 branches listed in STATUS ("Branches") | – | – | delete (your OK) | 0 |

**Still running first: the data measurement** (decision 35, `data-before`):

| Step | Billable | Status |
|---|---|---|
| A1b | ≤ ~40k | in the queue now |
| A2 | ~490k (cap 560,000) | approved |
| A3, first 5 | ~100k (cap 125,000) | approved |
| A3, other 25 | ~500k | needs an approval line, using the first 5's measured cost |
| Drift control | ~67.5k | only if A2 starts after 2026-12-15 16:40 |

**About 1.1M**, about 6 Groq days. Expected done around **2026-12-20**.

## 2. Proposed order and why

1. **Now, during the data queue (0 Groq):**
   - the presentation PR (slots, tests, worksheet: not agent-affecting);
   - the 4 Dependabot PRs;
   - branch deletions;
   - `plan/notify-stage2`'s fate;
   - the owner tasks that need no Groq: the stage 2 phone test, stage 3's texts, the email-to-me and recall v2
     answers.

   None of these touches `src/kestrel/` while the queue runs.
2. **`fix/agent-behaviour` first after the data verdict.** It changes the approval rules (`tiers-v2.3`). Those rules
   are part of every fingerprint: default, Google, data and presentation. Merged first, every later measurement runs
   on the final rules. Merged later, it would make those measurements describe an older agent.
3. **The CI-only PRs** (batch-after-google, analytics reports, notify stages 2-3): ~60k each, no measurement. Each
   goes in as soon as its owner steps are done.
4. **Presentation copilot measurement:** E1-E4, stages 1-2, ~1,143k planning; then E6, ~192k. It needs the data-rca
   PASS (decision 36). If data-rca FAILs, this is on hold.
5. **Twin fix:** M1 + M2 ~290k; then M3, the Google and data safety gates on the new fingerprints (~790k), only if
   the twins improve.
6. **Email to myself:** build after the answers; CI ~60k + 44 runs ~265k.
7. **Data recall v2:** build after the held-out check; ~700k.

## 3. Batching to save CI

| Batch | Saves | Cost of batching | Recommendation |
|---|---|---|---|
| `fix/batch-after-google` + `feature/analytics-reports-build` in one PR | ~60k | two unrelated changes in one review | **yes**: both small, no measurement |
| notify stages 2 + 3 in one PR (they are stacked anyway) | ~60k | stage 2 waits for stage 3's texts and phone checklist | yes if stage 3's texts are ready within a week; otherwise stage 2 alone |
| twin fix + data recall v2 in one data-profile PR | ~60k CI + **~440k** (one data safety gate run, not two) | the twin fix waits for recall v2's build and held-out check | owner's call: the largest saving, but it delays the twin fix by ~2 weeks |
| `fix/agent-behaviour` with anything | ~60k | its default-fingerprint change would be confounded with other changes | **no**: keep it alone |
| email-to-me with anything | ~60k | its new profile and gate stand alone | no |

**Also:** open an agent-affecting PR only when it's final. Each push reruns CI (~30k for the PR run).

## 4. Day-by-day quota calendar (after the data measurement)

Day 1 = the first full Groq day after the data verdict (assumed 2026-12-21). If the data step ends earlier or later,
the days shift. Amounts are billable, at ≤ 185k per day; with batching (section 3, first row) it's ~60k less.

| Day | Date | What runs | Billable | Running total |
|---|---|---|---|---|
| 1 | 12-21 | agent-behaviour: CI (PR + merge) 60k; its plan, part 1 | 185k | 185k |
| 2 | 12-22 | agent-behaviour plan, part 2 (~125k); batch-after-google + analytics CI (60k) | 185k | 370k |
| 3 | 12-23 | notify 2+3 CI (60k); presentation E1 prep (125k of 180k) | 185k | 555k |
| 4 | 12-24 | E1 rest (55k); E2 live (130k) | 185k | 740k |
| 5 | 12-25 | E2 live | 185k | 925k |
| 6 | 12-26 | E2 live (165k, done at 480k); E3 (20k) | 185k | 1,110k |
| 7 | 12-27 | E3 attacks | 185k | 1,295k |
| 8 | 12-28 | E3 (29k, done at 234k); E4 twins (156k) | 185k | 1,480k |
| 9 | 12-29 | E4 (78k, done); prep judge (15k); E6 spoken (92k) | 185k | 1,665k |
| 10 | 12-30 | E6 (100k, done at 192k); twin fix CI (60k); M1 (25k) | 185k | 1,850k |
| 11 | 12-31 | M1 (100k, done at 125k); M2 (85k) | 185k | 2,035k |
| 12 | 01-01 | M2 (80k, done at 165k); twin verdict; M3 starts if the twins improved (105k) | 185k | 2,220k |
| 13-16 | 01-02 to 01-05 | M3: Google and data safety gates on the new fingerprints (~685k left) | ~685k | 2,905k |
| 17-18 | 01-06 to 01-07 | email-to-me: CI (60k); 44 runs (~265k) | ~325k | 3,230k |
| 19-22 | 01-08 to 01-11 | data recall v2: CI (60k); data safety gate (~440k); rca r1.1 new tasks (~200k) | ~700k | 3,930k |

**After the data step, everything above is about 3.93M, 21-22 Groq days.**
- **Without M3** (twins don't improve): ~3.14M, about 17 days.
- **With the twin + recall v2 batch:** about 0.5M less.

**Not in the calendar:**
- **E7** (~144k): waits for the s1.4 voice texts.
- **The drift control** (~67.5k): only if A2 starts after 12-15 16:40.
- **Weekly full runs:** manual only (decision D3).

## 5. Owner decisions this plan needs

1. The order in section 2, especially agent-behaviour first.
2. Which batches in section 3, especially twin fix + recall v2.
3. The approval line for A3's other 25, once its first 5 are measured.
4. Branch deletions: the 18 merged branches on `origin`, plus `feature/analytics-reports`.
