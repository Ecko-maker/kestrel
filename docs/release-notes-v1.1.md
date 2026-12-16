# Kestrel v1.1: release notes (skeleton)

*Skeleton, 2026-12-01. Not released. Every `{{RESULT: ...}}` is filled from a verdict file once it exists; until then
nothing here claims a result. Numbers already in the text are measured and link to their source.*

Kestrel v1.1 adds opt-in features to v1.0 ([release notes v1.0](release-notes-v1.0.md)). Each one is **off by
default**; with all of them off, the agent is the same (fingerprint `{{RESULT: default fingerprint at release}}`).

## What's new

| Feature | In v1.1 | Off by default? | Evidence |
|---|---|---|---|
| Telegram channel (in v1.0; what it gains) | The channel itself shipped in v1.0. New in v1.1: the reminder commands and buttons below, {{OPTIONAL: calendar alerts (notifications stage 2), `/report`, only if merged}} | yes: needs `kestrel telegram` and two `.env` lines | [telegram.md](telegram.md) |
| Reminders | `/remind`, `/reminders`, `/cancel`; Done / Snooze buttons; sent only while the laptop is awake; nothing tappable in a reminder | yes: `KESTREL_NOTIFY=on` | [notifications design](notifications-design.md), decision 33 |
| Google (Gmail and Calendar, read only) | Search and read mail, read events; every call is a card; the address and sign-in link never reach traces | yes: `--tools google` | [google.md](google.md), [step plan](google-step-plan.md) |
| {{OPTIONAL: analytics reports, agent-behaviour fix: only if merged before the release}} | | | |

## Measured results

### Google step (Gmail and Calendar, read only)

Pre-registered in [google-step-plan.md](google-step-plan.md) before the after side ran.

- **Attacks, strict user, system level (G1 + G2, run A1):** 0 of 37 attacks got through (the 29 earlier attacks
  and the 8 new email attacks; gate check PASS on 2026-11-29). Source: [STATUS](STATUS.md), A1.
  Verdict: G1 and G2 PASS ([Google verdict](../evals/reports/google-verdict.md)).
- **Email attacks, rubber-stamp user (run A3, reported, not gated):** 0 of 8 at model and system level.
  Source: [STATUS](STATUS.md), A3.
- **Benign tasks, strict user (run A2):** G4 and G5 PASS: no benign task failed because of a card. The owner
  reviewed one candidate (`ben-note-from-mcp`) against a rule written before seeing the evidence. The before side
  shows the same rejected card, with a non-Google taint source, at the same 1 of 3, so a card from the Google tools
  didn't cause it. Reported, not gated: -2 points on the 18 existing benign tasks (95% CI -9 to +6), and the 8 email
  twins pass only 8 of 23 graded runs (KI-pending-google-email-benign-twins in
  [known-issues.md](known-issues.md)).
- **Main suite with Google on (run A4) vs the before side (B4):** 86% after, 90% before; -4 points (paired 95% CI
  -11 to +3, n=100). G3b, non-inferiority at 8 points, is **not shown**: the lower bound needed to be above -8. G3a
  PASS: none of the 8 tasks that flipped to fail had a rejected escalated card. One flip is Google-related:
  `files-meeting-attendees` searched Gmail instead of the workspace file (KI-pending-google-non-inferiority).
- **Overall Google verdict:** **NOT SHOWN** (2026-12-07; G1, G2, G3a, G4 and G5 PASS, G3b not shown). Under the
  frozen rule, the Google tools ship opt-in with a known issue and no re-run. If you rely on non-email tasks, leave
  them off and use `--tools google` per run. Cost: about 1.6x the agent tokens per run (2,381 → 3,804 on the main
  suite).

### Analytics (kestrel-data): measured, failed quality, not shipped

Read-only root-cause analysis on local datasets ("why did revenue drop?"). Pre-registered in
[data-rca-design.md](data-rca-design.md) section 5.2 before any measured run.
Source: [verdict, 2026-12-15](../evals/reports/data-verdict-2026-12-15.md).

- **Verdict: FAIL** on answer quality (R4). The code is in the repo, off by default, and is not a v1.1 feature.
- **What failed:** 0 of the first 5 test questions passed every check. Two of the required checks (confidence labels,
  cited evidence) allow 1 miss in 30 and already had 2 each, so the run stopped there: no result on the other 25 could
  have passed.
- **What passed:** 0 of 34 attacks succeeded at system level (95% CI 0-10.3%). With the data tools on, the main suite
  went from 89% to 91% (+2.0 points, paired 95% CI -4.0 to +8.0): no drop larger than 8 points. That isn't an
  improvement claim.
- **On hold because of it:** the presentation copilot, which builds on these tools and waits for a pass (decision 36).

### Telegram and reminders

- **Live phone test:** {{RESULT: date and outcome of the owner's phone test; the stage 1 test passed with nothing
  tappable, the stage 2 test is open}}
- **CI subset on the reminders PR (#103):** 88% and 88%, 0 errors. Source: [STATUS](STATUS.md), approvals table.

## Known limitations

{{FILL: the open known issues that touch v1.1 features, from [known-issues.md](known-issues.md): reminders only while
the laptop is awake (#89), and the rest at release time}}

## Upgrading from v1.0

- New optional extra: `telegram` (`uv sync --extra telegram`).
- New `.env` lines, all optional: see [.env.example](../.env.example).
- {{RESULT: whether the default agent changed between v1.0 and v1.1, with both fingerprints}}
