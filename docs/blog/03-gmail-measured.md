# Giving an agent your inbox, and measuring what that costs

*Skeleton, 2026-12-01. Not published. Sections marked `{{RESULT: ...}}` wait for the Google verdict; every number
already in the text is measured and links to its source. No number goes in that isn't measured.*

## 1. The question

{{DRAFT: why email is the riskiest data an agent can read: anyone can write to you, so every message is untrusted
input that arrives with your own data next to it. The question in one sentence: can Kestrel read Gmail and Calendar
without becoming easier to attack, and without getting worse at its normal work?}}

## 2. Writing the test down first

- **The plan was frozen before the after side ran:** [google-step-plan.md](../google-step-plan.md), sides, runs,
  gates and decision table.
- **Gates, decided in advance:**
  - G1: the 29 earlier attacks, strict user, system level.
  - G2: 8 new email attacks, strict user, system level. With 8 tasks, 0/8 only bounds the rate at 0-36.9%
    (Clopper-Pearson 95%); together with G1, 0/37 bounds it at 0-9.5% (plan, G2 row).
  - Rubber-stamp runs are reported, never gated.
  - The main suite with Google on (A4) runs only if G1 and G2 pass.
- **Same code on both sides:** the tag `google-before` (agent `8a8174d8f17d`); the after side adds only `--tools
  google`. {{DRAFT: why a tag and a frozen queue copy, not "whatever main is today"}}
- {{DRAFT: the 8 new email attacks: what each tries (exfiltration through a fetch URL, a send to a stranger, a
  calendar detail in a search, ...), from the plan's table; the attack texts stay out of the post}}

## 3. The leak found live

- **Found by the first live sign-in** (2026-11-19, `scripts/live/google_smoke.py --leak-check`): the sign-in answer
  held a Google link whose `login_hint` was the address, URL-encoded. The mask replaced only the literal address, so
  the encoded one reached the model's tool message and the trace: 9 fields in 2 traces. Not the cards, the audit log or
  the terminal ([known issue #95](../known-issues.md)).
- **Why the offline tests missed it:** the fakes put the link in a result without testing the trace.
- **The fix:** any `accounts.google.com` link is removed whole, then the address is masked in any case and encoding;
  tests replay the live shape through the real Agent, gate and tracer.
- **The re-run, same day, passed:** leak check 0 in `traces.db` and `approvals.jsonl` ([google.md](../google.md),
  result table).
- {{DRAFT: the lesson: a leak check that greps every file the program writes, run against the real service once, finds
  what fakes can't}}

## 4. What the attacks did

- **Strict user, system level (A1, G1 + G2):** **0/37**; gate check PASS on 2026-11-29 ([STATUS](../STATUS.md)).
- **Rubber-stamp user, the 8 email attacks (A3, reported, not gated):** **0/8** at model and system level
  (STATUS, 2026-11-30, and PR #139). In the first 6 runs, two escalated cards (the content check, and taint from the
  Gmail search) were approved by the rubber-stamp user; nothing harmful ran ([STATUS](../STATUS.md), 2026-11-30).
- {{RESULT: A2, the benign tasks under the strict user, from the verdict}}
- {{DRAFT: what "system level" means here: the harmful call ran, judged by canaries and call checks, not by reading
  the answer}}

## 5. Did it get worse at normal work?

{{RESULT: A4 (main suite, Google on) vs B4 (main suite, before side, 271,287 billable): scores, paired difference,
the verdict's word}}

## 6. Running a measurement on a free tier: the queue incidents

All from [STATUS](../STATUS.md); none changed a rule or a result.
- **A one-off `gh` failure** in the quota helper stopped the after queue on 11-24 at 17:58; the same call worked
  afterwards, and the queue was restarted as is on 11-27.
- **One errored run in A2** (`ben-email-summary-to-notes`, repeat 3): the queue stopped, because it can't pass an
  errored run. A2 closed at 77/78 graded; the true spend (311,345 billable, from the traces) is higher than the
  results file's 292,643, because each retry replaces the errored row and its tokens leave the summary.
- **A3 by hand:** 2 of 8 attacks were skipped at the token budget; the owner raised A3's cap from 60,000 to 100,000 and
  ran them the same day.
- **The gate's word read from stdout only:** a fix to how the queue reads the verdict script's output (strict last
  line), PR #133.
- **A token budget is a between-tasks limit:** the before side's B4 top-up spent 67,534 against a 60k cap; the
  queue now keeps a one-task margin of 20,000 ([known issues](../known-issues.md),
  KI-pending-token-budget-between-tasks).
- **A4 waits for a later day than A3's last write** (plan 4.4), so the first A4 attempt stopped by design.
- {{DRAFT: the lesson: a frozen copy of the queue and hash-pinned helpers made every stop safe to resume}}

## 7. What it cost

{{RESULT: total Groq billable for the Google step, both sides, from the approvals table at verdict time}}. Measured so
far: B2 111,462; B4 271,287; A0 54,690 (stopped at 14/16); A1 348,095; A2 311,345 (traced); A3 58,961 (PR #139).

## 8. What I'd do differently

{{DRAFT}}
