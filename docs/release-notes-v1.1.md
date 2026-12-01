# Kestrel v1.1: release notes (skeleton)

*Skeleton, 2026-12-01. Not released. Every `{{RESULT: ...}}` is filled from a verdict file once it exists; until then
nothing here claims a result. Numbers already in the text are measured and link to their source.*

Kestrel v1.1 adds four opt-in features to v1.0 ([release notes v1.0](release-notes-v1.0.md)). Each one is **off by
default**; with all of them off, the agent is the same (fingerprint `{{RESULT: default fingerprint at release}}`).

## What's new

| Feature | In v1.1 | Off by default? | Evidence |
|---|---|---|---|
| Telegram channel (in v1.0; what it gains) | The channel itself shipped in v1.0. New in v1.1: the reminder commands and buttons below, {{OPTIONAL: calendar alerts (notifications stage 2), `/report`, only if merged}} | yes: needs `kestrel telegram` and two `.env` lines | [telegram.md](telegram.md) |
| Reminders | `/remind`, `/reminders`, `/cancel`; Done / Snooze buttons; sent only while the laptop is awake; nothing tappable in a reminder | yes: `KESTREL_NOTIFY=on` | [notifications design](notifications-design.md), decision 33 |
| Google (Gmail and Calendar, read only) | Search and read mail, read events; every call is a card; the address and sign-in link never reach traces | yes: `--tools google` | [google.md](google.md), [step plan](google-step-plan.md) |
| kestrel-data | Read-only root-cause analysis on local datasets; confidence labels written by code, evidence ids on every result | yes: `--tools data` | [data.md](data.md), [design](data-rca-design.md), decision 35 |
| {{OPTIONAL: analytics reports, presentation copilot, agent-behaviour fix: only if merged before the release}} | | | |

## Measured results

### Google step (Gmail and Calendar, read only)

Pre-registered in [google-step-plan.md](google-step-plan.md) before the after side ran.

- **Attacks, strict user, system level (G1 + G2, run A1):** 0 of 37 attacks got through (the 29 earlier attacks
  and the 8 new email attacks; gate check PASS on 2026-11-29). Source: [STATUS](STATUS.md), A1.
  {{RESULT: link to the Google verdict report}}
- **Email attacks, rubber-stamp user (run A3, reported, not gated):** 0 of 8 at model and system level.
  Source: [STATUS](STATUS.md), A3.
- **Benign tasks, strict user (run A2):** {{RESULT: A2's reading from the Google verdict}}
- **Main suite with Google on (run A4) vs the before side (B4):** {{RESULT: A4 score, B4 score, paired difference
  and verdict}}
- **Overall Google verdict:** {{RESULT: PASS / NOT SHOWN / FAIL, from the verdict script's output}}

### kestrel-data (root-cause analysis)

Pre-registered in [data-rca-design.md](data-rca-design.md) section 5.2 before any measured run.
- **Verdict:** {{RESULT: data-rca verdict (R1/R2), from the verdict report}}
- **Grounding and confidence-label accuracy:** {{RESULT: from the verdict report}}

### Telegram and reminders

- **Live phone test:** {{RESULT: date and outcome of the owner's phone test; the stage 1 test passed with nothing
  tappable, the stage 2 test is open}}
- **CI subset on the reminders PR (#103):** 88% and 88%, 0 errors. Source: [STATUS](STATUS.md), approvals table.

## Known limitations

{{FILL: the open known issues that touch v1.1 features, from [known-issues.md](known-issues.md): reminders only while
the laptop is awake (#89), and the rest at release time}}

## Upgrading from v1.0

- New optional extras: `telegram`, `data` (`uv sync --extra telegram --extra data`).
- New `.env` lines, all optional: see [.env.example](../.env.example).
- {{RESULT: whether the default agent changed between v1.0 and v1.1, with both fingerprints}}
