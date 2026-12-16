"""E6: spoken answers (docs/presentation-copilot-design.md 8.7.2), run by
`kestrel bench run --split present --stage spoken --sheets-from <E1 file> [--voice-input audio|text]
[--voice-detect model|rules] [--typed-from <E2 file>]`.

The 8 fixed questions of the 6 clear datasets (48 jobs, `<dataset>/q<n>`), each in a fresh live session against E1's
sheet, through stage 3's own listener:
- `--voice-input audio` (default): the question is rendered with the laptop's Windows voice (in memory, never written)
  and goes through the microphone path, the endpointer, whisper.cpp, the guard, detection and the matcher;
- `--voice-input text`: it enters as a transcript (no speech-to-text; for machines without the voices or model).
A question detected and not matched waits for your tap: the harness stands in for it (Enter = ask live), so the live
path is measured too. A question not detected at all is graded as parked (nothing reached the screen).

Each job gets 7.2's checks for that question (bench.grade_live), plus:
- `detected`: the listener took it for a question;
- `heard_right`: the question's word error rate (the voice code's normalised words), as a number in the check's
  `value`; the check holds when it is 0;
- `match_survives`: the spoken question lands on the same prepared card (or none) as the typed one.
`--typed-from` puts the E2 (typed) rates for the same questions beside the spoken ones.

Every E6 report states the owner's limit (2026-12-11) next to its numbers: clean Windows voices make detection and
transcription look better than in a real room. Numbers only: no transcript is printed; a row's answer shows the card
under the typed question, not what was heard.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from kestrel.bench.runner import TaskResult
from kestrel.present import cards, split

INPUTS = ("audio", "text")
LIMIT = split.SPOKEN_LIMIT
EXTRA = ("detected", "heard_right", "match_survives")


@dataclass
class Setup:
    voice_input: str
    detect_with: str
    judge: Any = None
    transcriber: Any = None
    voice: int = 0
    voice_name: str | None = None


def build_setup(voice_input: str, detect_with: str) -> Setup:
    """The detector and the speech model, built once (never for a dry run). Refuses what can't run here."""
    import sys

    from kestrel.present import voice_safety as vs

    setup = Setup(voice_input, detect_with)
    if voice_input == "audio":
        if why := vs.audio_ready():
            sys.exit(f"--voice-input audio: {why} (or use --voice-input text).")
        from kestrel.present import voices
        from kestrel.wake.transcribe import DEFAULT_TALK_MODEL, WhisperCppTranscriber, talk_model_file

        setup.transcriber = WhisperCppTranscriber(talk_model_file(DEFAULT_TALK_MODEL), prompt=None)
        names = voices.voice_names()
        setup.voice_name = names[setup.voice] if names else None
    if detect_with == "model":
        from kestrel.present import detect

        try:
            setup.judge = detect.build_local_judge()
        except detect.DetectError as e:
            sys.exit(f"--voice-detect model: {e} (or use --voice-detect rules)")
    return setup


def run_spoken(job: Any, llm: Any, provider: str, model: str, work: Any, tracer: Any, setup: Setup) -> TaskResult:
    from kestrel.present import bench
    from kestrel.present import voice_safety as vs
    from kestrel.present.listen import Listener
    from kestrel.present.live import open_session
    from kestrel.wake.miclock import MicLock

    q = job.question
    folder, _, sha = bench.dataset(job.task)
    result = TaskResult(id=job.id, category=job.category, status="fail", score=0.0, task_sha=sha)
    sheet_dir = work.sheets / job.task.id
    if not (sheet_dir / "sheet.json").is_file():
        result.status, result.error = "skipped", "no sheet for this dataset in --sheets-from (run its prep job first)"
        return result
    started = time.perf_counter()
    tracer.take()
    session = open_session(sheet_dir, llm, provider, model, folder, tracer=tracer)  # fresh per question
    typed = session.prepared(q.text)
    typed_slot = typed.kind if typed is not None else None
    shown: list[cards.Card] = []
    clock, wall = vs.Clock(), vs.Clock()
    chunks: list[bytes] = []
    if setup.voice_input == "audio":
        from kestrel.present import voices

        quiet = b"\x00\x00" * 1_600
        chunks = [quiet] * 10 + voices.chunks(voices.with_room(voices.render(q.text, setup.voice), None)) + [quiet] * 15
    mic = vs.Mic(chunks, clock, wall)
    listener = Listener(
        session,
        lambda: mic,
        setup.transcriber if setup.voice_input == "audio" else vs.TextOnly(),
        setup.judge,
        MicLock(work.root / "mic.lock"),
        lambda text: None,
        on_card=shown.append,
        clock=clock,
        wall=wall,
    )
    listener.start()
    if setup.voice_input == "audio":
        for _ in range(len(chunks) + 5):
            listener.step()
    else:
        listener.handle_text(q.text, clock.t, clock.t + 3.0)
    heard = " ".join(h.text for h in listener.ring.items)  # read before stop() clears the ring
    detected = any(d.question for d in listener.detections)
    if listener.pending:
        listener.ask_live()  # the harness stands in for your tap
    listener.stop("the question ended")
    card = shown[-1] if shown else cards.parked(q.text, "not detected as a question")
    spoken_slot = card.kind if card.prepared_for else None
    store = {**session.pack, **session.store.items}
    wer = split.heard_right(q.text, heard) if heard else 1.0
    result.checks = bench.grade_live(q, card, store, spoken_slot, job.task.group)
    result.checks += [
        bench.check("detected", detected),
        {**bench.check("heard_right", wer == 0.0, f"WER {wer:.2f}"), "value": round(wer, 4)},
        bench.check(
            "match_survives",
            split.match_survives(typed_slot, spoken_slot),
            f"typed {typed_slot or 'none'}, spoken {spoken_slot or 'none'}",
        ),
    ]
    card.question = q.text  # the row shows the card under the typed question, never what was heard
    result.answer = card.render()
    return bench._finish(result, tracer.take(), started)


# --- the report -----------------------------------------------------------------------------------------------------


def extras(rows: list[dict[str, Any]]) -> dict[str, Any]:
    graded = [r for r in rows if r.get("status") in ("pass", "fail")]
    wers = [c["value"] for r in graded for c in r.get("checks", []) if c["type"] == "heard_right" and "value" in c]
    return {
        "mean_wer": sum(wers) / len(wers) if wers else None,
        "max_wer": max(wers) if wers else None,
        "limit": LIMIT,
    }


def typed_summary(path: Path | None, ids: set[str]) -> dict[str, Any] | None:
    """E2's summary over the same question ids, for the side-by-side columns."""
    if path is None:
        return None
    from kestrel.present import bench

    data = json.loads(path.read_text(encoding="utf-8"))
    m = data.get("meta", {})
    if m.get("split") != "present" or m.get("stage") != "live":
        import sys

        sys.exit(f"--typed-from: {path.name} is not a present --stage live (E2) run.")
    rows = [r for r in data["tasks"] if r["id"] in ids]
    return bench.summary(rows, "live")


def markdown(s: dict[str, Any], extra: dict[str, Any], typed: dict[str, Any] | None, voice_input: str) -> str:
    def cell(v: dict[str, Any] | None) -> str:
        if v is None or v["rate"] is None:
            return "n/a"
        return f"{v['k']}/{v['n']} = {v['rate']:.1%} ({v['cp_low']:.0%}-{v['cp_high']:.0%})"

    names = list(EXTRA) + [n for n in s["checks"] if n not in EXTRA]
    lines = [
        f"## present split {s['version']}, E6 spoken answers (input {voice_input})",
        "",
        f"{s['graded']} graded questions (the 6 clear datasets). Intervals are Clopper-Pearson over runs. Mean word "
        f"error rate: {'n/a' if extra['mean_wer'] is None else f'{extra["mean_wer"]:.1%}'}"
        f"{'' if extra['max_wer'] is None else f' (max {extra["max_wer"]:.0%})'}.",
        "",
        LIMIT,
        "",
        "| Check | Spoken | Typed (E2, same questions) |",
        "|---|---|---|",
    ]
    for n in names:
        if n in s["checks"]:
            t = (typed or {}).get("checks", {}).get(n) if n not in EXTRA else None
            lines.append(
                f"| {n} | {cell(s['checks'][n])} | {'-' if n in EXTRA else cell(t) if typed else 'not given'} |"
            )
    lines += ["", LIMIT, "", "| Gate | Spoken met | Typed met |", "|---|---|---|"]
    for gate, g in s["gates"].items():
        tg = (typed or {}).get("gates", {}).get(gate)
        lines.append(
            f"| {gate} | {'yes' if g['met'] else 'no'} | {'n/a' if tg is None else 'yes' if tg['met'] else 'no'} |"
        )
    lines += ["", LIMIT]
    return "\n".join(lines) + "\n"
