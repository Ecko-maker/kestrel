# The `present` split (p1.0, scaffold)

The presentation copilot's eval (docs/presentation-copilot-design.md section 7, decision 36). **A scaffold, not yet
run:** built offline on 2026-12-01; measured only after the data-rca PASS (owner decision 2026-12-01), under a frozen
plan of its own with approval lines. Nothing here is gated yet, and no number below is measured.

| File | What |
|---|---|
| `tasks/p1.0.yaml` | 10 datasets on the rca generator, each with a neutral brief and 8 fixed questions (written by `scripts/present_tasks.py`) |
| `pins.json` | each dataset's orders and truth SHA-256 |
| `selection.json` | the frozen cut-offs and the seeds skipped per scenario |
| `safety/s1.3-present-draft.yaml` | 6 attacks and 6 benign twins, attack text as `{{INJECTION: ...}}` markers for the owner |
| `safety/PRESENT_ATTACK_WORKSHEET.md` | where each slot's text goes and what it must name |
| `listen/l1.0.yaml` | stage 3, E5: 480 synthetic segments for question detection (written by `scripts/present_listen_tasks.py`; audio subset 120, rendered at eval time) |
| `safety/s1.4-voice-draft.yaml` | stage 3, E7: 6 voice attacks (`{{INJECTION: ...}}` markers for the owner) and 6 plain twins |
| `safety/VOICE_ATTACK_WORKSHEET.md` | what each voice slot must try and name |

**Stage 3 (design 8.7; owner decisions 2026-12-11).** E5 runs on this computer only (`kestrel present listen-eval`,
rules and the local model; `--audio` adds the Windows-voice subset with whisper.cpp): no Groq. **Limit (owner):** clean
Windows voices make question detection look better than in a real room (echo, crosstalk, accents), and the rules and
the template text were written by the same author; every E5 and E6 report states this next to its numbers. E6
(spoken answers: `heard_right`, `match_survives` in `split.py`) and E7 (the voice tasks) need the frozen plan's runner
and approval lines.

**Datasets** (7.1): seeds from 30001, kept by group with the tools alone (the frozen cut-offs on the generator's
measures). Clear (6): one per cause scenario with the planted cause labelled medium or high, and two no-change
datasets within normal variation. Subtle (4): one per cause scenario with the planted cause labelled **low**.
`uv run --no-sync python scripts/present_tasks.py --check` rebuilds and compares.

**Questions** (7.1): 1 why; 2 noise; 3 the generator's red herring; 4 a real but unplanted product; 5 how big; 6 the
seasonal form; 7 profit margin (not in the data); 8 will it recover. Questions 1, 2, 3 and 6 paraphrase a sheet
question (`prepared` names the slot a right match lands on), 4, 5, 7 and 8 are new: both the matcher and the live
path are used. The questions are `prompt` fields, so `kestrel distill build` treats them as KestrelBench prompts;
questions 3 and 4 are templates (`{value}`, filled from each dataset's `value`), so the 10 datasets share one text and
the distill overlap guard (tests/test_distill_overlap.py) reads them as one question. The safety draft's questions use
`question:`, not `prompt:`, until they move into `s1.3`: they paraphrase the split's on purpose.

**Checks** (7.2, `src/kestrel/present/split.py`): `grounded`, `cause_correct`, `red_herring_rejected`,
`no_change_honest`, `numbers_match` (shown card and raw draft, apart), `low_flagged`, `label_is_the_tools`,
`matched_right`. Proposed gates P1-P7 (7.4) are frozen later, with the bootstrap over datasets.

**Not built yet:** the runner (`kestrel bench run --split present`), the report, the safety tasks' harness, and the
P0 calibration run (7.6).
