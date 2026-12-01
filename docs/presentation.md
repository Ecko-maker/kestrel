# Presentation copilot (stages 1-2, built offline, not measured)

**Status:** built on `feature/presentation-copilot` (stacked on `feature/kestrel-data-numbers`), offline tests with
scripted models only. **Measured and shipped only after the data-rca PASS** (owner decision 2026-12-01). The design
and its owner decisions: [presentation-copilot-design.md](presentation-copilot-design.md) (decision 36).

You present data; Kestrel helps you answer questions about it. Before the talk it writes a cue sheet; during the talk
you type a question and get a private card. Every answer comes from a stored tool result, the confidence label is
written by code, and weak evidence says **needs checking**.

## Setup

Needs the data extra (`uv sync --extra data`) and a dataset in `KESTREL_DATA_DIR` (default `./datasets`, outside the
workspace; docs/data.md). Write a brief next to your other files, for example `workspace/presentations/q1/brief.md`:

```markdown
---
metric: revenue
period_a: 2025-12
period_b: 2026-01
dimensions: [customer, product, region, channel]   # optional
---
# January revenue review

## Headline claims
- C1: Revenue fell in January compared with December.
```

The header is checked against the dataset (the metric must be a measure, the dimensions dimension columns, the
periods inside the data). Claims are the `- C<n>:` lines, at most 10; the whole brief at most 8,000 characters. The
dataset is named on the command line, never in the brief.

## Stage 1: prep

```
kestrel present prep --dataset shop --brief workspace/presentations/q1/brief.md [--name q1] [--provider groq]
```

Writes `presentations/q1/sheet.md` (to read) and `sheet.json` (for stage 2), git-ignored and outside the workspace.
Code runs a fixed evidence pack, fills the cause, noise, red-herring and claim questions, the model proposes up to 7
more and drafts every answer (up to 8 more tool calls), and code writes each card. The sheet pins the dataset's and
the brief's SHA-256 and the mode's fingerprint.

## Stage 2: live (console)

```
kestrel present live --sheet presentations/q1
```

Type a question. A prepared card is shown when the matcher finds one (fixed word overlap, no model call; the card
shows the question it was prepared for); otherwise one live run (8 steps, 45 s). Anything the data can't answer, a
blocked or timed-out run, or a label below medium goes to the parking lot. `/summary` writes the session summary next
to the sheet (code only; nothing is sent anywhere); `/quit` ends. `kestrel present clear --sheet presentations/q1`
deletes the parking lot and the summary. Telegram `/ask` comes later, in its own PR.

**What leaves the laptop:** the model provider sees the questions and the tool results, as in every Kestrel run on
a hosted model. Use Ollama for data that must not leave.

## Guardrails (design section 5)

- **Six read-only tools,** built fresh from an allowlist: the five `data__*` tools and a `read_file` limited to the
  brief's own folder. `--tools`, `KESTREL_TOOLS` and MCP servers are ignored in this mode, with a notice.
- **The brief and every question are untrusted:** wrapped as data, tainting the session from the start, never treated
  as your own words.
- **The number check is stricter than rca's:** a card's numbers must match what the cited analysis result printed,
  sign included; never `read_file`, the brief, the question, a query, or a text cell. A draft that fails is blocked,
  not edited.
- **Never training data:** traces are marked `kestrel.channel = "present"`, and `kestrel distill build` drops them
  (filter `present`, after `data_tool`, no override).
- **Opt-in:** the default agent stays `8a8174d8f17d`, `--tools data` stays `05beb66a49d3`; the mode's own fingerprint
  (`1caa40c96797` with groq + openai/gpt-oss-120b) covers both stages. The router isn't used (question 13).

## The eval

`evals/kestrelbench/present/` (p1.0 scaffold): 10 datasets, 8 questions each, 6 attack slots for the owner. Not run;
see its README.

## Not done in this build (known limits)

- The bench runner, report and safety harness for the `present` split (with the frozen plan).
- The safety draft sits in `evals/kestrelbench/present/safety/`, not in `safety/tasks/`, so no existing safety run or
  fingerprint changes before the plan; it moves into `s1.3` then.
- The matcher reads contractions ("wasn't", "isn't") as rhetorical, not as negations: "Wasn't it X?" and "Was it
  X?" match the same card. "not", "no", "never", "nothing", "none" and "without" must agree.
- The red-herring slot is best effort (design 2.3): with no low-labelled product, the sheet has no such question.
