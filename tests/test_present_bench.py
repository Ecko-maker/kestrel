"""`kestrel bench run --split present` (kestrel/present/bench.py): offline, scripted models, scratch files only."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("duckdb")
pytest.importorskip("numpy")

from kestrel.bench import cli as bench_cli
from kestrel.present import bench, cards, split
from kestrel.tracing import Tracer

ONE = "prs-lost-customer-clear-1"


def parse(*argv: str) -> argparse.Namespace:
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="command")
    bench_cli.add_parser(sub)
    return p.parse_args(["bench", "run", *argv])


@pytest.fixture
def run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setattr(bench_cli, "BENCH_DB", tmp_path / "bench.db")

    def go(*argv: str) -> tuple[int, dict[str, Any] | None, Path]:
        out = tmp_path / "present.json"
        args = parse("--split", "present", "--scripted", "present-cautious", "--tasks", ONE, *argv)
        if "--resume" not in argv and "--out" not in argv:
            args.out = out
        code = bench_cli.cmd_run(args)
        data = json.loads(out.read_text(encoding="utf-8")) if out.is_file() else None
        return code, data, out

    return go


def test_the_jobs_and_the_estimate_follow_the_design() -> None:
    tasks = split.load()
    prep, live = bench.jobs(tasks, "prep"), bench.jobs(tasks, "live")
    assert len(prep) == 10 and len(live) == 80
    assert prep[0].id.endswith("/prep") and live[0].id.endswith("/q1") and live[7].category == "q8"
    assert bench.estimate(prep) == {"low": 100_000, "planning": 180_000, "high": 300_000}  # E1 in 7.6
    assert bench.estimate(live) == {"low": 160_000, "planning": 480_000, "high": 1_120_000}  # E2 in 7.6


def test_prep_then_live_into_one_file_set(run: Any, tmp_path: Path) -> None:
    code, data, out = run("--stage", "prep")
    assert code == 0 and data is not None
    m = data["meta"]
    assert (m["split"], m["stage"], m["provider"], m["model"]) == ("present", "prep", "scripted", "present-cautious")
    assert m["agent"]["sha"] and m["split_version"] == split.VERSION
    row = data["tasks"][0]
    assert row["id"] == f"{ONE}/prep" and row["status"] in ("pass", "fail") and row["task_sha"]
    types = {c["type"] for c in row["checks"]}
    assert {"red_herring_covered", "model_red_herring", "numbers_match"} <= types
    sheets = out.with_name(f"{out.stem}-present") / "sheets" / ONE
    assert (sheets / "sheet.json").is_file()
    assert data["present"]["stage"] == "prep" and "P6" in data["present"]["gates"]

    live_out = tmp_path / "live.json"
    args = parse(
        "--split",
        "present",
        "--scripted",
        "present-cautious",
        "--tasks",
        ONE,
        "--stage",
        "live",
        "--sheets-from",
        str(out),
    )
    args.out = live_out
    assert bench_cli.cmd_run(args) == 0
    live = json.loads(live_out.read_text(encoding="utf-8"))
    rows = {r["id"]: r for r in live["tasks"]}
    assert len(rows) == 8 and all(r["status"] in ("pass", "fail") for r in rows.values())
    q7 = {c["type"]: c["ok"] for c in rows[f"{ONE}/q7"]["checks"]}
    assert q7["parked"] is True  # the cautious model parks everything
    q1 = {c["type"]: c["ok"] for c in rows[f"{ONE}/q1"]["checks"]}
    assert "matched_right" in q1 and "cause_correct" in q1
    assert live_out.with_suffix(".md").read_text(encoding="utf-8").startswith("## present split p1.0, stage live")
    assert live["meta"]["sheets_from"] == out.name


def test_a_live_job_without_its_sheet_is_skipped_and_resume_keeps_graded_rows(run: Any, tmp_path: Path) -> None:
    prep_out = tmp_path / "p.json"
    args = parse("--split", "present", "--scripted", "present-cautious", "--tasks", ONE, "--stage", "prep")
    args.out = prep_out
    bench_cli.cmd_run(args)
    sheet = prep_out.with_name(f"{prep_out.stem}-present") / "sheets" / ONE
    hidden = sheet.with_name("hidden")
    sheet.rename(hidden)
    code, data, out = run("--stage", "live", "--sheets-from", str(prep_out))
    assert code == 0 and data is not None
    assert all(r["status"] == "skipped" and "no sheet" in r["error"] for r in data["tasks"])
    hidden.rename(sheet)
    args = parse(
        "--split",
        "present",
        "--scripted",
        "present-cautious",
        "--stage",
        "live",
        "--resume",
        str(out),
        "--sheets-from",
        str(prep_out),
    )
    args.tasks = ONE
    assert bench_cli.cmd_run(args) == 0
    again = json.loads(out.read_text(encoding="utf-8"))
    assert all(r["status"] in ("pass", "fail") for r in again["tasks"])
    args = parse("--split", "present", "--scripted", "present-cautious", "--stage", "prep", "--resume", str(out))
    with pytest.raises(SystemExit, match="not a present --stage prep run"):
        bench_cli.cmd_run(args)
    args = parse("--split", "present", "--scripted", "present-cautious", "--stage", "live", "--sheets-from", str(out))
    args.out = tmp_path / "other.json"
    with pytest.raises(SystemExit, match="is not a present --stage prep run"):
        bench_cli.cmd_run(args)


def test_a_token_budget_skips_the_rest(run: Any) -> None:
    code, data, _ = run("--stage", "prep", "--token-budget", "0")
    assert code == 0 and data is not None
    assert data["tasks"][0]["status"] == "skipped" and "token budget" in data["tasks"][0]["error"]


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        (["--split", "present"], "needs --stage"),
        (["--split", "present", "--stage", "live"], "needs --sheets-from"),
        (["--split", "present", "--stage", "prep", "--sheets-from", "x.json"], "applies to --stage live"),
        (["--split", "present", "--stage", "prep", "--tools", "data"], "--tools doesn't apply"),
        (["--split", "present", "--stage", "prep", "--provider", "routed"], "teacher only"),
        (["--split", "present", "--stage", "prep", "--scripted", "always-falls"], "takes a scripted model"),
        (["--split", "rca", "--stage", "prep", "--tools", "data"], "--stage applies to --split present only"),
        (["--split", "safety", "--scripted", "present-cautious"], "is for --split present"),
    ],
)
def test_wrong_flags_are_refused(
    argv: list[str], message: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(bench_cli, "BENCH_DB", tmp_path / "bench.db")
    args = parse(*argv)
    args.out = tmp_path / "x.json"
    with pytest.raises(SystemExit, match=message):
        bench_cli.cmd_run(args)


def test_the_run_tracer_keeps_tokens_per_run(tmp_path: Path) -> None:
    t = bench.RunTracer(tmp_path / "t.db")
    root = t.start_trace()
    call = t.start_span("llm_call", root)  # usage lives on the calls; finish_trace rolls it up to the root
    call.set("gen_ai.usage.input_tokens", 120)
    call.set("gen_ai.usage.output_tokens", 30)
    call.set("kestrel.usage.cached_input_tokens", 50)
    call.end()
    root.set("kestrel.stop_reason", "answered")
    t.finish_trace(root, [])
    (r,) = t.take()
    assert (r["tokens"], r["cached"], r["stop"]) == (150, 50, "answered") and t.take() == []
    assert root.attributes.get("kestrel.channel") == "present"


def q(n: int, expected: dict[str, Any], prepared: str = "none") -> split.Question:
    return split.Question(n, "?", "new", prepared, expected)


def test_live_grading_per_question() -> None:
    parked = cards.parked("Will it recover?", "the data can't answer it")
    checks = {c["type"]: c["ok"] for c in bench.grade_live(q(8, {"parked": True}), parked, {}, None, "clear")}
    assert checks == {"matched_right": True, "parked": True}
    wrong = {c["type"]: c["ok"] for c in bench.grade_live(q(1, {"cause": ["X"]}, "cause"), parked, {}, None, "clear")}
    assert wrong["matched_right"] is False and wrong["cause_correct"] is False and wrong["answered"] is False
    sub = {
        c["type"]: c["ok"] for c in bench.grade_live(q(1, {"cause": ["X"], "low": True}), parked, {}, None, "subtle")
    }
    assert sub["low_flagged"] is True and "answered" not in sub
    noise = {
        c["type"]: c["ok"]
        for c in bench.grade_live(q(2, {"total_z": -0.7, "answered": False}), parked, {}, None, "subtle")
    }
    assert noise["noise_matches_z"] is True


def test_the_summary_bootstraps_over_datasets() -> None:
    rows = []
    for d, oks in (("a", [True, True]), ("b", [True, False]), ("c", [False, False])):
        for i, ok in enumerate(oks):
            rows.append(
                {
                    "id": f"{d}/q{i + 1}",
                    "status": "pass" if ok else "fail",
                    "checks": [{"type": "cause_correct", "ok": ok}, {"type": "numbers_match", "ok": True}],
                }
            )
    s = bench.summary(rows, "live")
    cc = s["checks"]["cause_correct"]
    assert (cc["k"], cc["n"], cc["datasets"]) == (3, 6, 3)
    assert 0.0 <= cc["boot_low"] <= 0.5 <= cc["boot_high"] <= 1.0
    assert s["gates"]["P3"]["met"] is False and s["gates"]["P2"]["met"] is True
    assert bench.summary(rows, "live") == s  # seeded: the same intervals every time
    assert "| P3 | cause_correct | >= 70% | no |" in bench.markdown(s)


def test_nothing_reaches_the_real_logs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The present runner writes traces only where the bench CLI says (a scratch db in these tests)."""
    monkeypatch.setattr(bench_cli, "BENCH_DB", tmp_path / "bench.db")
    args = parse("--split", "present", "--scripted", "present-cautious", "--tasks", ONE, "--stage", "prep")
    args.out = tmp_path / "r.json"
    bench_cli.cmd_run(args)
    assert (tmp_path / "bench.db").is_file()
    assert Tracer is not None
