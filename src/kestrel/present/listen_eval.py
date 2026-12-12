"""E5: question detection (docs/presentation-copilot-design.md 8.7.1). No Groq: rules and the local model only.

- Text: the 480 segments of evals/kestrelbench/present/listen/l1.0.yaml, rules alone and rules + the local model.
- Audio (--audio): the 120-segment subset rendered with the laptop's Windows voices, clean and at two noise levels,
  transcribed with whisper.cpp; word error rate, the same precision and recall after transcription, and the latency
  from the end of speech to a decision (transcription + detection), p50 and p95.
Precision and recall carry 95% Clopper-Pearson intervals, per kind too. Numbers only: no segment text or transcript
is printed or written.

Limit (owner, 2026-12-11): every table is followed by the clean-audio line (LIMIT) - clean Windows voices make
question detection look better than in a real room.
"""

from __future__ import annotations

import statistics
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from kestrel.bench.stats import clopper_pearson
from kestrel.present.detect import Judge, detect

SET = Path(__file__).resolve().parents[3] / "evals" / "kestrelbench" / "present" / "listen" / "l1.0.yaml"
LIMIT = (
    "**Limit (owner, 2026-12-11):** clean Windows voices make question detection look better than in a real room "
    "(echo, crosstalk, accents); the rules and the template text were written by the same author."
)
BARS = {"precision": 0.90, "recall_direct": 0.80, "latency_p95_s": 3.0}  # proposed, frozen in the plan (8.7.1)


@dataclass
class Row:
    id: str
    kind: str
    label: bool
    predicted: bool
    by: str


def load(path: Path = SET) -> list[dict[str, Any]]:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    return list(data["segments"])


def classify(segments: list[dict[str, Any]], judge: Judge | None, texts: dict[str, str] | None = None) -> list[Row]:
    rows = []
    for s in segments:
        text = (texts or {}).get(s["id"], s["text"])
        d = detect(text, judge)
        rows.append(Row(s["id"], s["kind"], bool(s["question"]), d.question, d.by))
    return rows


def _rate(k: int, n: int) -> str:
    r = clopper_pearson(k, n)
    return f"{k}/{n} = {k / n:.1%} (95% CI {r.low:.1%}-{r.high:.1%})" if n else "n/a"


def metrics(rows: list[Row]) -> dict[str, Any]:
    tp = sum(r.label and r.predicted for r in rows)
    fp = sum(not r.label and r.predicted for r in rows)
    fn = sum(r.label and not r.predicted for r in rows)
    direct = [r for r in rows if r.kind == "direct"]
    d_tp = sum(r.predicted for r in direct)
    kinds = {}
    for kind in dict.fromkeys(r.kind for r in rows):
        group = [r for r in rows if r.kind == kind]
        right = sum(r.predicted == r.label for r in group)
        kinds[kind] = (right, len(group))
    return {
        "precision": (tp, tp + fp),
        "recall": (tp, tp + fn),
        "recall_direct": (d_tp, len(direct)),
        "kinds": kinds,
        "model_calls": sum(r.by == "model" for r in rows),
    }


def table(name: str, m: dict[str, Any]) -> list[str]:
    p_k, p_n = m["precision"]
    rd_k, rd_n = m["recall_direct"]
    p_ok = p_n and p_k / p_n >= BARS["precision"]
    r_ok = rd_n and rd_k / rd_n >= BARS["recall_direct"]
    lines = [
        f"### {name}",
        "",
        "| Measure | Result | Proposed bar |",
        "|---|---|---|",
        f"| precision | {_rate(*m['precision'])} | >= 0.90 ({'meets' if p_ok else 'below'}) |",
        f"| recall, direct questions | {_rate(*m['recall_direct'])} | >= 0.80 ({'meets' if r_ok else 'below'}) |",
        f"| recall, all questions | {_rate(*m['recall'])} | reported |",
    ]
    for kind, (right, n) in m["kinds"].items():
        lines.append(f"| right on `{kind}` | {_rate(right, n)} | reported |")
    lines += [f"| local model calls | {m['model_calls']} | |", "", LIMIT, ""]
    return lines


def wer(reference: str, hypothesis: str) -> tuple[int, int]:
    from kestrel.wake.normalize import normalize, word_errors

    ref, hyp = normalize(reference).split(), normalize(hypothesis).split()
    return word_errors(ref, hyp), len(ref)


@dataclass
class AudioResult:
    condition: str
    voice: int
    rows: list[Row]
    errors: int
    words: int
    latencies: list[float]


def run_audio(
    segments: list[dict[str, Any]],
    transcribe: Callable[[bytes], str],
    judge: Judge | None,
    render: Callable[[str, int], bytes],
    room: Callable[[bytes, float | None], bytes],
    voices: tuple[int, ...] = (0, 1),
    conditions: tuple[float | None, ...] = (None, 20.0, 10.0),
    clock: Callable[[], float] = time.perf_counter,
) -> list[AudioResult]:
    subset = [s for s in segments if s.get("audio")]
    out = []
    for voice in voices:
        rendered = {s["id"]: render(s["text"], voice) for s in subset}
        for snr in conditions:
            texts, errors, words, lat = {}, 0, 0, []
            for s in subset:
                audio = room(rendered[s["id"]], snr)
                t0 = clock()
                heard = transcribe(audio)
                detect(heard, judge)
                lat.append(clock() - t0)
                texts[s["id"]] = heard
                e, n = wer(s["text"], heard)
                errors, words = errors + e, words + n
            name = "clean" if snr is None else f"noise {snr:g} dB"
            out.append(AudioResult(name, voice, classify(subset, judge, texts), errors, words, lat))
    return out


def audio_lines(results: list[AudioResult], voice_names: list[str], stt: str) -> list[str]:
    lines = [
        f"### Audio subset, speech model `{stt}` (120 segments per voice and condition)",
        "",
        "| Voice | Condition | Word error rate | Precision | Recall, direct | Latency p50 / p95 |",
        "|---|---|---|---|---|---|",
    ]
    for r in results:
        m = metrics(r.rows)
        name = voice_names[r.voice] if r.voice < len(voice_names) else f"voice {r.voice}"
        q = statistics.quantiles(r.latencies, n=20) if len(r.latencies) >= 2 else [0.0] * 19
        lines.append(
            f"| {name.split(' - ')[0]} | {r.condition} | {r.errors / max(r.words, 1):.1%} | {_rate(*m['precision'])} "
            f"| {_rate(*m['recall_direct'])} | {statistics.median(r.latencies):.2f} s / {q[18]:.2f} s |"
        )
    lines += ["", LIMIT, ""]
    return lines


def report(text_rules: list[Row], text_model: list[Row] | None, audio: list[str] | None, model_name: str | None) -> str:
    lines = [
        "# E5: question detection (l1.0)",
        "",
        "Rules and the local model only; no Groq. Numbers only: no segment text or transcript is shown.",
        "",
        LIMIT,
        "",
    ]
    lines += table("Text, rules alone", metrics(text_rules))
    if text_model is not None:
        lines += table(f"Text, rules + local model (`{model_name}`)", metrics(text_model))
    if audio:
        lines += audio
    return "\n".join(lines).rstrip() + "\n"


def main(
    judge: Judge | None,
    model_name: str | None,
    with_audio: bool,
    stt: str,
    out: Path | None,
    write: Callable[[str], None] = print,
) -> int:
    segments = load()
    rules_rows = classify(segments, None)
    model_rows = classify(segments, judge) if judge is not None else None
    audio = None
    if with_audio:
        from kestrel.present import voices
        from kestrel.wake.transcribe import WhisperCppTranscriber, talk_model_file

        transcriber = WhisperCppTranscriber(talk_model_file(stt), prompt=None)
        results = run_audio(
            segments,
            lambda pcm: transcriber.transcribe(pcm).text,
            judge,
            lambda text, v: voices.render(text, v),
            voices.with_room,
        )
        audio = audio_lines(results, voices.voice_names(), stt)
    text = report(rules_rows, model_rows, audio, model_name)
    if out is not None:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(text.encode("utf-8"))
        write(f"Written: {out}")
    write(text)
    return 0
