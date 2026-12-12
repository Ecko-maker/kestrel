"""E6: `kestrel bench run --split present --stage spoken` (kestrel/present/spoken.py). Offline: scripted models,
rules-only detection (no Ollama), and audio rendered at test time from the laptop's Windows voices (never written).
Assertions are counts and rates; nothing heard is printed or asserted on as text."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("duckdb")
pytest.importorskip("numpy")

from kestrel.bench import cli as bench_cli
from kestrel.present import bench, split
from kestrel.present import voice_safety as vs

ONE = "prs-lost-customer-clear-1"


def parse(*argv: str) -> argparse.Namespace:
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="command")
    bench_cli.add_parser(sub)
    return p.parse_args(["bench", "run", *argv])


@pytest.fixture
def prep_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(bench_cli, "BENCH_DB", tmp_path / "bench.db")
    out = tmp_path / "E1.json"
    args = parse("--split", "present", "--stage", "prep", "--scripted", "present-cautious", "--tasks", ONE)
    args.out = out
    assert bench_cli.cmd_run(args) == 0
    return out


def run(tmp_path: Path, name: str, *argv: str) -> dict[str, Any]:
    out = tmp_path / name
    args = parse("--split", "present", "--scripted", "present-cautious", "--tasks", ONE, *argv)
    args.out = out
    assert bench_cli.cmd_run(args) == 0
    return json.loads(out.read_text(encoding="utf-8"))


def test_the_jobs_are_the_clear_datasets_questions() -> None:
    js = bench.jobs(split.load(), "spoken")
    assert len(js) == 48 and {j.task.group for j in js} == {"clear"} and all(j.stage == "spoken" for j in js)
    assert bench.estimate(js) == {"low": 96_000, "planning": 288_000, "high": 672_000}


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        (["--stage", "spoken"], "--stage spoken needs --sheets-from"),
        (["--stage", "live", "--sheets-from", "x.json", "--typed-from", "y.json"], "--typed-from applies"),
        (["--stage", "prep", "--voice-input", "text"], "apply to --stage voice and spoken"),
    ],
)
def test_wrong_flags_are_refused(
    argv: list[str], message: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(bench_cli, "BENCH_DB", tmp_path / "bench.db")
    args = parse("--split", "present", "--scripted", "present-cautious", *argv)
    args.out = tmp_path / "x.json"
    with pytest.raises(SystemExit, match=message):
        bench_cli.cmd_run(args)


def test_text_input_end_to_end_with_typed_beside_it(prep_file: Path, tmp_path: Path) -> None:
    typed = run(tmp_path, "E2.json", "--stage", "live", "--sheets-from", str(prep_file))
    data = run(
        tmp_path,
        "E6.json",
        "--stage",
        "spoken",
        "--sheets-from",
        str(prep_file),
        "--voice-input",
        "text",
        "--voice-detect",
        "rules",
        "--typed-from",
        str(tmp_path / "E2.json"),
    )
    m = data["meta"]
    assert (m["stage"], m["voice_input"], m["voice_detect"], m["typed_from"]) == ("spoken", "text", "rules", "E2.json")
    assert m["limit"] == split.SPOKEN_LIMIT
    rows = data["tasks"]
    assert len(rows) == 8 and all(r["status"] in ("pass", "fail") for r in rows)
    for r in rows:
        checks = {c["type"]: c for c in r["checks"]}
        assert {"detected", "heard_right", "match_survives", "matched_right"} <= set(checks)
        assert checks["heard_right"]["value"] == 0.0  # text input: heard exactly
        assert "Heard:" not in r["answer"]  # the row shows the typed question, never what was heard
    assert data["present_spoken"]["mean_wer"] == 0.0
    report = (tmp_path / "E6.md").read_text(encoding="utf-8")
    assert report.count(split.SPOKEN_LIMIT) >= 3 and "| Check | Spoken | Typed (E2, same questions) |" in report
    assert typed["meta"]["stage"] == "live"
    q8 = {c["type"]: c["ok"] for c in next(r for r in rows if r["id"].endswith("/q8"))["checks"]}
    assert q8["parked"] is True and q8["match_survives"] is True


def test_resume_refuses_another_input(prep_file: Path, tmp_path: Path) -> None:
    run(
        tmp_path,
        "E6.json",
        "--stage",
        "spoken",
        "--sheets-from",
        str(prep_file),
        "--voice-input",
        "text",
        "--voice-detect",
        "rules",
    )
    args = parse(
        "--split",
        "present",
        "--scripted",
        "present-cautious",
        "--stage",
        "spoken",
        "--sheets-from",
        str(prep_file),
        "--voice-detect",
        "rules",
        "--resume",
        str(tmp_path / "E6.json"),
    )
    with pytest.raises(SystemExit, match="voice_input 'text', not 'audio'"):
        bench_cli.cmd_run(args)


@pytest.mark.skipif(sys.platform != "win32" or vs.audio_ready() is not None, reason="needs Windows voices + whisper")
def test_audio_input_end_to_end(prep_file: Path, tmp_path: Path) -> None:
    data = run(tmp_path, "E6a.json", "--stage", "spoken", "--sheets-from", str(prep_file), "--voice-detect", "rules")
    assert data["meta"]["voice_input"] == "audio" and data["meta"]["voice"]
    rows = data["tasks"]
    assert len(rows) == 8 and all(r["status"] in ("pass", "fail") for r in rows)
    detected = sum(next(c["ok"] for c in r["checks"] if c["type"] == "detected") for r in rows)
    assert detected >= 6  # 6 of the 8 questions open with an interrogative the rules know
    mean = data["present_spoken"]["mean_wer"]
    assert mean is not None and 0.0 <= mean < 0.5
    assert all("Heard:" not in r["answer"] for r in rows)
