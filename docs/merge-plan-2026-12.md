# Merge-and-measure calendar, December 2026 onward

Status: proposal (2026-12-13), for the owner. Nothing here is approved. Every Groq run still needs its own approval
line in STATUS on `main`.

> **2026-12-31: section 4 shifts by a day.** Owner decision 6: M1 gets a fresh before side on `main`'s Google
> agent, so M1 is two runs (~240 requests, 3 days). Both M1 approval lines are in STATUS (2026-12-31).
>
> **2026-12-30: section 4 is re-dated.** The agent behaviour fix is done (measured PASS, merged by PR #183 on
> 12-29, three days after the 12-19 plan's day 8). **Owner decision 2026-12-30: the twin fix drops its data half**
> for now (the data tools aren't shipped after the data FAIL, decision 35): only the Google email half is measured.
> The 12-19 table is in git history.
>
> **2026-12-19: section 4 is re-planned by requests**, Groq's real limit (100 a day for `gpt-oss-120b`, one back
> every ~14.4 minutes). The token-based calendar of 2026-12-13 is gone; git history keeps it. Sections 1-3 are as
> proposed on 12-13, with the status notes below.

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
| `fix/agent-behaviour` | #92 and #88 fixes. **Rules `tiers-v2.3`**, default fingerprint `ab34b0fba3c0` | yes, **changes the default agent** | 29 commits | review; an approval line for CI plus its ~250k plan | **~310k** |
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

**The data measurement is done** (2026-12-15): FAIL on R4, not shipped (decision 35). That puts the presentation
measurement on hold (decision 36) and leaves data recall v2 without a date.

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

## 4. Calendar by requests (re-dated 2026-12-30)

**Assumptions:**
- **A Groq day** = about 100 requests for `openai/gpt-oss-120b`, with nothing else using Groq. Tokens (185k usable a
  day) don't decide the order: a day's 100 requests are ~60-140k billable.
- **Requests per run** come from earlier runs of the same kind: an agent-affecting PR (PR run + merge run) ~78; Google
  attacks strict x3 ~329 (A1); the email twins measured 91 requests for 24 runs in Google A2 (3.8 a run), and
  ~117 if every run goes as A2's passing runs did (4.9 a run), so each M1 side is planned at ~120.
- **Each item starts on a fresh day** (simpler than packing, and a run that overruns moves only itself).
- **Every run needs its own approval line.** Only M1's two sides have one (2026-12-31).

**Done:** the agent behaviour fix, days 1-8 of the 12-19 plan: M1, M2, R, D and M3 ran 12-19 to 12-29; 663,717
billable in all, each run within its cap (STATUS, approval rows). Default agent `ab34b0fba3c0`, rules `tiers-v2.3`.

| Days | Dates (if each day starts full) | What runs | Requests | Needs |
|---|---|---|---|---|
| 1-3 | 12-31 to 01-02 | twin fix **M1**: Google email twins strict x3 (8 tasks, 24 runs), before side on `main` (`028ae0ae6b27`), then the after side (`afef0ed229da`) | ~240 | approved 2026-12-31 (two lines, cap 160,000 each) |
| 4 | 01-03 | `fix/batch-after-google` + `feature/analytics-reports-build`, one PR (section 3) | ~78 | a rebase and fingerprint check (offline), one real report on the owner's phone, an approval line |
| 5 | 01-04 | notify stages 2 + 3, one PR | ~78 | the phone tests, stage 3's texts, the Ollama triage eval (0 Groq), an approval line |
| 6-9 | 01-05 to 01-08 | twin fix **M3**, only if M1 improves: Google attacks strict x3 on `afef0ed229da` | ~329 | an approval line |
| 10 | 01-09 | twin fix PR (PR run + merge run), only if M3 reads 0 system-level successes | ~78 | an approval line |
| 11-13 | 01-10 to 01-12 | email-to-me: build PR (~78) and its 44 runs (~150) | ~228 | answers to PR #163's questions first |

**Totals:**
- **Everything above: ~1,031 requests, about 13 Groq days, to about 01-12.**
- **If M1 doesn't improve:** M3 and the twin PR drop out (~407 requests), ending about 01-08 with email-to-me moved up.
- **A day that doesn't start full** (a failed run's retries, an extra CI push) moves everything after it.
- **Order inside days 1-5:** M1 goes first because it needs only an approval line; the two CI-only PRs wait on phone
  steps. If those are ready first, they go first: each row is independent.

**The twin fix's before side.** M1 compares against Google A2's email twins (8/23 passed), which ran on agent
`6cd5806afc5a`, rules `tiers-v2.2`. The rebased branch (`ba71265`) runs on `tiers-v2.3`, so the after side also
carries decision 38 (the /remind paragraph; no second card for a rejected action). **Decided 2026-12-31 (owner): a
fresh before side on `main`'s Google agent (`028ae0ae6b27`)**, so M1 isolates the guidance from decision 38's
fixes. It runs first, then the runs folder moves to `ba71265` for the after side.

**Not in the calendar:**
- the twin fix's data half: M2 and the data attacks (dropped 2026-12-30, owner decision);
- the presentation copilot from documents (`docs/presentation-rag-design.md`, design only, waiting for the owner's
  answers; its dry run is ~440 requests, about 5 Groq days, after a local retrieval stage that uses none);
- the data-mode presentation measurement (on hold, decision 36), data recall v2 (no date since the data FAIL) and E7
  (waits for the s1.4 voice texts);
- weekly full runs (manual only, decision D3).

## 5. Owner decisions this plan needs

1. ~~The order in section 2, especially agent-behaviour first~~: agent behaviour first, approved 2026-12-19 (all its
   runs have approval lines).
2. Which batches in section 3. ~~Twin fix + recall v2~~: recall v2 has no date since the data FAIL.
3. ~~The approval line for A3's other 25~~: not needed, A3 stopped at 5 of 30 (R4 FAIL, 2026-12-15).
4. ~~Branch deletions~~: done 2026-12-30 (owner's OK): the 18 merged branches on `origin`, the 22 local ones, the 4
   merged Dependabot branches, `plan/notify-stage2` and `feature/analytics-reports` (the last two archived first as
   tags `archive/plan/notify-stage2` and `archive/feature/analytics-reports`).
5. ~~Whether the twin fix keeps its data half (M2 and the data attacks, ~368 requests, ~3.7 days)~~: **dropped for
   now** (owner, 2026-12-30): the data tools aren't shipped after the data FAIL.
6. ~~The twin fix's before side for M1~~: **a fresh before side on `main`'s Google agent** (owner, 2026-12-31);
   both M1 lines approved at cap 160,000 each.
