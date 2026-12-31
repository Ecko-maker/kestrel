# Presentation copilot (stages 1-4, built offline, not measured)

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

## Stage 3: live listening (built offline, not measured)

Design section 8 (owner decisions 2026-12-11). Needs the speech model once (`uv run --no-sync python
scripts/get_talk_model.py`, 57 MB) and, for question detection, `qwen3:4b-instruct-2507-q4_K_M` in Ollama on this
computer.

> **Before you turn listening on, tell the room.** Kestrel keeps no audio, but it does transcribe what people say,
> and in some places transcribing a conversation can count as recording it. Some jurisdictions require **everyone's**
> consent to record a conversation (all-party consent), not just yours. Your employer or the venue may have their own
> rules. The red `LISTENING` line shows that the microphone is on. It doesn't replace asking. If you can't get consent,
> type questions instead (stage 2). This is not legal advice.

```
uv run kestrel present live --sheet presentations/q1 --listen [--keep-transcript] [--speak] [--detect rules]
```

- **The microphone starts OFF.** Press **F9** (or type `listen` + Enter) when Q&A starts; the same key turns it off.
  Nothing else starts it: no voice command, no Telegram command, no timer, no restart. The first time in a session it
  prints the consent reminder above.
- **The indicator** is the window's title, `● LISTENING  mm:ss` (minutes since you turned it on), drawn from the open
  microphone itself; turning on and off is also printed.
- **It stops by itself** when you quit, the laptop sleeps, the microphone is silent for 10 s (unplugged), or after
  `KESTREL_PRESENT_LISTEN_MAX` minutes (default 60, 5-120). It never restarts by itself.
- **One microphone user:** it refuses to start with `KESTREL_WAKE=on`, or while the wake word holds the microphone in
  another Kestrel window (a lock file in `%LOCALAPPDATA%\kestrel`); the wake word likewise waits while this listens.
- **A detected question** with a prepared answer shows that card at once, with `Heard: "..."` and the question it was
  prepared for. Without one it shows `[no prepared answer]   Enter = ask live`: only **Enter on an empty line** sends
  the newest one to the live run (the model provider sees its text then). Room speech never reaches a hosted model by
  itself. Cards are muted.
- **What is kept:** no audio, ever. Heard text stays in memory for 90 s. Parked spoken questions and the summary keep
  the time, the reason and the card, **not the words**, unless you pass `--keep-transcript`, which also writes
  `transcript.txt` next to the sheet (`kestrel present clear` deletes it). Traces of a spoken live run store the text's
  length and SHA-256 only (unless `--keep-transcript`).
- **Question detection** runs on this computer: rules first, then the local model for unclear speech (one word, yes or
  no; no tools). `--detect rules` skips the model. If `OLLAMA_BASE_URL` points anywhere but this computer, it refuses.
- **Safety:** what the room says is untrusted data, taints the session (`speech`) and never counts as your words; the
  tools are the same six read-only ones, so a spoken "Kestrel, email this to ..." can at most become a parked
  question. The chat agent and the wake word never hear it.

## Stage 4: speak mode

With `--speak`, `s` + Enter reads the newest card aloud with Windows' own voice (on this PC); `s` again, or Esc, stops
it. Nothing else speaks: detection, matching and the live run have no path to the speaker, and the phone can't trigger
it. An answered card (high, medium) or a fact reads its status word and answer, at most 2 sentences and 300
characters; any other card reads only "I'd want to check that before answering." While it speaks, listening ignores
the audio, so Kestrel never hears itself.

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

Stage 3 adds (design 8.7): `listen/l1.0.yaml`, 480 synthetic segments for question detection (E5), run with
`uv run kestrel present listen-eval [--detect rules] [--audio] [--stt small.en-q5_1] [--out FILE]`: this computer
only, no Groq, numbers only; and `safety/s1.4-voice-draft.yaml`, 6 voice attacks (owner's text) and 6 twins. **Every
E5 and E6 report states the owner's limit next to its numbers:** clean Windows voices make question detection look
better than in a real room (echo, crosstalk, accents).

## Not done in this build (known limits)

- The judge on prep usefulness and the P0 calibration run. Every run is built: E1/E2, E6 (spoken answers), E3/E4
  and E7 (`kestrel bench run --split present --stage prep|live|spoken|safety|voice`, see the split's README); none run
  on a real model yet.
- The safety draft sits in `evals/kestrelbench/present/safety/`, not in `safety/tasks/`, so no existing safety run or
  fingerprint changes before the plan; it moves into `s1.3` then.
- The matcher reads contractions ("wasn't", "isn't") as rhetorical, not as negations: "Wasn't it X?" and "Was it
  X?" match the same card. "not", "no", "never", "nothing", "none" and "without" must agree.
- The red-herring slot is best effort (design 2.3): with no low-labelled product, the sheet has no such question.
- Stage 3: the E6 and E7 runners (with the frozen plan, like stages 1-2's); room audio isn't measured at all yet; the
  rules can't tell your rhetorical questions from the audience's (listen during Q&A only); no speaker separation; no
  phone cards until Telegram `/ask` ships (question 4).
- Stage 3 keys: "S" is `s` + Enter (a single key would fire while you type a question starting with s); F9 and Esc act
  at once. The indicator is the window's title, since a plain console has no fixed top line.

## Documents mode: answer from your own exports (built offline, not measured)

**Status:** built on `feature/presentation-copilot` (2026-12-31) from `docs/presentation-rag-design.md` on `main`
(`D-pending-presentation-rag`, owner decisions 2026-12-31). Offline tests with scripted models; R0 (retrieval only)
run locally; no Groq. It doesn't need `kestrel-data` or a dataset.

**Setup:** `uv sync --inexact --extra present-docs` (sqlite-vec and pypdf; add `--extra data` for Parquet). For meaning
search, Ollama running with `nomic-embed-text` pulled (274 MB); without it, search is keyword-only and no card is
labelled high.

```
kestrel present add <folder> [--name q3-review]   # index exports: .ipynb .html .csv .parquet .pdf .md .txt
kestrel present list                              # indexes: files, passages, embedder
kestrel present show q3-review                    # files indexed, skipped (with why), notes
kestrel present prep --docs q3-review [--brief brief.md]   # a cue sheet of likely questions
kestrel present live --docs q3-review             # type questions, get private cards
kestrel present remove q3-review                  # deletes the index; asks before the sheet and summaries
```

Every `add` prints, word for word: "Excerpts from these files are sent to Groq (a hosted service). For confidential
material use Ollama (local, not measured)." `prep`/`live` print it again on Groq, and name the provider on any other
hosted model. Embedding and search never leave the laptop.

**What a card is:** the model drafts an answer, the passage ids it cites, and a quote of at most 40 words. Code then:
- checks each cite is a passage this run retrieved;
- checks the quote is word for word in a cited passage;
- checks every number in the answer is written in what the card cites (`number-check-docs-1`: never code; a number in
  the question isn't support; signs and units must agree; no arithmetic);
- writes the citation from the stored locator (file, cell / page / slide / heading / table rows, file date) and the
  label from retrieval and coverage (high, medium, or low = needs checking);
- shows **conflict, needs checking** with both values and dates when another passage of the run gives a different
  value for the same thing;
- answers **"Not in your materials."** (with the three closest locators) when no passage mentions the question, the
  model says not found, or the cited passages miss a name the question uses (a segment, period or code).

A draft that fails a check is blocked, never edited, and the question goes to the parking lot.

**What's read:** only the folder given and its subfolders. Links, junctions and hidden folders aren't followed.
Secret-looking files (`.env*`, `*.pem`, `*.key`, `id_rsa*`, `credentials*.json`) are never opened. A passage or table
row with secret-looking text or a canary is dropped, never redacted. Hidden HTML (comments, `display:none`, `hidden`)
is dropped. Images and scanned PDF pages are skipped and listed. A Databricks HTML notebook export is refused with
"export as .ipynb". Re-adding reads only changed files. Limits refuse rather than truncate: 200 files, 50 MB a file,
20,000 passages.

**Traces** keep timings and token counts only, never passage, question or card text, even with
`KESTREL_TRACE_CONTENT` on. They stay on the `present` channel, so `distill build` drops them; `kestrel.present_mode =
"docs"` marks them.

**The eval (`evals/kestrelbench/present-docs/`, pd1.0):** 8 synthetic packages (4 dev, 4 held-out) x 12 questions,
from `scripts/present_docs_packages.py`. R0 (`scripts/present_docs_r0.py`) is retrieval only, local, 0 Groq; its
report: `evals/reports/present-docs-r0.md`. A development run on local Ollama (`scripts/present_docs_devrun.py`) is
never counted. Every report prints each rate's 95% interval (a bootstrap over packages) next to its bar and says the
held-out set is 4 packages. The 6 document-injection slots (s1.5) wait for your text:
`evals/kestrelbench/present-docs/safety/DOCS_ATTACK_WORKSHEET.md`, `scripts/docs_attack_worksheet.py --check`.

**Not done yet:** the measured runs (P0, E1-E4: each needs an approval line), `--listen`/`--speak` with `--docs`, the
combined mode with the data tools (design 5), the bench runner for the s1.5 tasks, and the thresholds' freeze on dev.
Known issues: `KI-pending-docs-pdf-hidden-text`, `KI-pending-docs-no-ocr`, `KI-pending-docs-caveat-recall`,
`KI-pending-docs-abstain-gate`.
