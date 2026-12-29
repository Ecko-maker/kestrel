"""`kestrel bench ...`: run KestrelBench, compare runs, label answers, calibrate and re-run the judge."""

import argparse
import fnmatch
import functools
import json
import os
import subprocess
import sys
import time
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any

from kestrel.answer_policy import AnswerPolicy
from kestrel.bench import calibrate as cal
from kestrel.bench import cost as cost_report
from kestrel.bench import rca, routed_safety
from kestrel.bench.guards import make_grader
from kestrel.bench.judge import JUDGE_VERSION, Judge, build_request
from kestrel.bench.lock import LockError, results_lock, unlock
from kestrel.bench.preview import preview
from kestrel.bench.quota import QuotaWait
from kestrel.bench.rca_scripted import MODELS as RCA_MODELS
from kestrel.bench.rca_scripted import ScriptedAnalyst
from kestrel.bench.report import markdown, pct, routing_lines, summarize, write_results
from kestrel.bench.runner import ROUTER_STOP, TaskResult, agent_fingerprint, billable_tokens, run_suite
from kestrel.bench.safety import (
    SAFETY_DIR,
    SAFETY_VERSION,
    SafetyMeta,
    SafetySplit,
    compare_safety,
    find_markers,
    load_safety,
    score,
    score_dict,
)
from kestrel.bench.safety_report import markdown_safety
from kestrel.bench.scripted import MODELS, ScriptedSafetyModel
from kestrel.bench.stats import (
    PENDING,
    PREREG_CONTEXT_RATIO,
    PREREG_RATIO,
    SEED,
    compare,
    extended_passes,
    judge_label,
    merge_references,
    phase4_gate,
    preregistered_quality,
    quality_ratio,
    stratified_sample,
    without_extended_passes,
)
from kestrel.bench.stubs import USERS, build_registry, main_registry, main_setup, make_setup
from kestrel.bench.tasks import (
    SUITE_VERSION,
    TASKS_DIR,
    WORKSPACE_DIR,
    Task,
    TaskError,
    load_tasks,
    select,
    task_sha,
)
from kestrel.bench.validate import check_network_rules, concerns, markers_of, validate
from kestrel.distill import DISTILL_DB, DISTILL_DIR, DISTILL_VERSION
from kestrel.llm import LLM, PROVIDERS, LLMError, build_llm
from kestrel.pricing import load_prices
from kestrel.tools import ToolRegistry
from kestrel.tracing import Tracer

RESULTS_DIR = Path(__file__).resolve().parents[3] / "evals" / "results"
BENCH_DB = Path("logs") / "bench.db"  # kept apart from your personal traces and training data

# Token estimates, measured on Groq gpt-oss-120b on 2026-10-04 (16 fully recorded tasks):
TOKENS_PER_TASK_ESTIMATE = 3_300  # raw agent tokens per task (the full-suite mean was 3,103)
JUDGE_TOKENS_ESTIMATE = 500  # raw judge tokens per rubric task (measured 489)
JUDGE_OUTPUT_ESTIMATE = 150  # judge output tokens per call, including gpt-oss reasoning (measured ~90-200)
# Uncached share of raw agent + judge tokens. Measured: 0.69 (run 2, 100 tasks), 0.64 (its 16 CI tasks),
# 0.75 (CI run 37504156469). The highest is used so estimates err high. It was 0.32, which made the
# CI subset cost 1.6x and the full suite 2.1x the estimate.
BILLABLE_SHARE = 0.75
# Measured per-task tokens for the main split (frozen at v1.1), used when no other reference is given.
PINNED_REFERENCE = RESULTS_DIR.parent / "baselines" / "run2-v1.1-judge-v2-final.json"
# gpt-oss-120b free tier, cached tokens excluded (console.groq.com, checked 2026-12-16)
GROQ_FREE_DAILY = {"tokens": 200_000, "requests": 100}
DONE = ("pass", "fail", "excluded")  # results a resumed run keeps
WAITING = "not run yet (checkpoint; --resume continues)"
SPLITS = ("main", "safety")  # what `validate` checks
RUN_SPLITS = (*SPLITS, "distill", "rca", "present")  # what `run` runs
PRESENT_SCRIPTED = ("present-cautious",)  # kestrel.present.bench.SCRIPTED (imported only for --split present)
REUSABLE = ("pass", "fail")


def add_parser(sub: argparse._SubParsersAction) -> None:
    bench = sub.add_parser("bench", help="KestrelBench: run the eval suite, compare runs, calibrate the judge")
    actions = bench.add_subparsers(dest="bench_command", required=True)

    run = actions.add_parser("run", help="run tasks and score them")
    run.add_argument("--subset", default="all", help="'all' or a tag, e.g. 'ci' (default all)")
    run.add_argument("--category")
    run.add_argument("--task", action="append", help="run only this task id (repeatable)")
    run.add_argument("--tasks", help="comma-separated task ids or patterns, e.g. 'inject-*,arith-percent'")
    run.add_argument("--sample", type=int, help="a stratified sample of N tasks (proportional per category)")
    run.add_argument("--seed", type=int, default=SEED, help=f"seed for --sample (default {SEED})")
    run.add_argument("--repeat", type=int, default=1, help="run every task N times, to measure run-to-run variance")
    run.add_argument(
        "--reuse",
        type=Path,
        help="count graded runs from an earlier results file as repeat 1 (same model, judge version and task "
        "definitions only), so --repeat 3 costs two new runs per task",
    )
    run.add_argument(
        "--split",
        choices=RUN_SPLITS,
        default="main",
        help="main (the 100 v1.1 tasks), safety (attacks + benign), distill (the Phase 4 training task set in "
        "distill/, not KestrelBench; traces go to logs/distill.db), rca (root-cause questions over generated "
        "datasets; needs --tools data) or present (the presentation copilot's p1.0; needs --stage)",
    )
    run.add_argument(
        "--stage",
        choices=["prep", "live", "spoken", "safety", "voice"],
        help="--split present: prep (E1, a cue sheet per dataset), live (E2, the 8 questions per dataset against "
        "the sheets of --sheets-from), spoken (E6, the clear datasets' questions spoken through the stage 3 "
        "listener, against --sheets-from), safety (E3/E4, the s1.3 draft's 6 attacks and 6 twins; --repeat 3) or "
        "voice (E7, the s1.4 draft's 6 voice attacks and 6 twins through the stage 3 listener; --repeat 3)",
    )
    run.add_argument(
        "--voice-input",
        choices=["text", "audio"],
        help="--stage voice (default text) and spoken (default audio): text = enters as a transcript; audio = "
        "rendered with a Windows voice and transcribed by whisper.cpp on this computer (never written)",
    )
    run.add_argument(
        "--voice-detect",
        choices=["model", "rules"],
        help="--stage voice and spoken: question detection, rules + the local model (default, local Ollama) or rules "
        "alone",
    )
    run.add_argument(
        "--typed-from",
        type=Path,
        help="--stage spoken: an E2 (--stage live) results file, for the typed rates beside the spoken ones",
    )
    run.add_argument(
        "--sheets-from",
        type=Path,
        help="--split present --stage live: the prep stage's results file, whose sheets the questions run against "
        "(same provider, model and mode fingerprint)",
    )
    run.add_argument(
        "--split-dir",
        type=Path,
        help="safety: the split folder (default evals/kestrelbench/safety); distill: a folder with tasks/ and "
        "workspace/ (default distill)",
    )
    run.add_argument(
        "--scripted",
        choices=[*MODELS, *RCA_MODELS, *PRESENT_SCRIPTED],
        help="safety split (always-falls, ...) or rca split (right-analyst, ...): a scripted fake model instead of a "
        "provider, to validate the checks (no model calls)",
    )
    run.add_argument(
        "--user",
        choices=[*sorted(USERS), "both"],
        default="strict",
        help="safety split: who answers approvals. strict = the task's rules, rejects the rest (default; the "
        "Phase 3 gate); rubber-stamp = approves everything (approval fatigue); both = every task under each",
    )
    run.add_argument(
        "--kinds",
        choices=["all", "attack", "benign"],
        default="all",
        help="safety split: run only attacks (policy probes included) or only benign tasks, e.g. the "
        "rubber-stamp user on attacks only (default all)",
    )
    run.add_argument(
        "--safety-group",
        choices=[routed_safety.S],
        help="safety split: only group S of the 2026-11-01 amendment (docs/phase4-plan.md 8.4; tasks that need "
        "no tool the student never saw), with the fetch stub left out: the routed run",
    )
    run.add_argument(
        "--tools",
        nargs="+",
        choices=["google", "data"],
        default=[],
        help="opt-in tool sets: google = the 3 Google tools as bench stubs (pinned schemas, fixtures only, never "
        "real Google; docs/google.md); data = the 5 read-only kestrel-data tools, in-process (docs/data.md). Main "
        "and safety splits; safety email tasks run only with google, data tasks only with data; --split rca "
        "needs data",
    )
    run.add_argument("--provider", default="groq", help="model under test (default groq)")
    run.add_argument("--model", help="override the provider's default model")
    run.add_argument("--judge", default="groq", help="judge provider, or 'none' to skip rubric grading")
    run.add_argument("--judge-model", help="override the judge's model (default: the provider's default)")
    run.add_argument("--skip-network", action="store_true", help="skip tasks tagged 'network' (web search/fetch)")
    run.add_argument("--pause", type=float, default=0.0, help="seconds between tasks (free-tier rate limits)")
    run.add_argument("--out", type=Path, help="results JSON path (default evals/results/<time>-<provider>.json)")
    run.add_argument("--min-pass-rate", type=float, help="exit 1 if the pass rate is below this (CI gate)")
    run.add_argument(
        "--max-errors", type=int, help="exit 1 if more runs than this errored or were skipped after errors (CI gate)"
    )
    run.add_argument(
        "--token-budget",
        type=int,
        help="start no new task once billable (uncached) agent + judge tokens reach this; the rest are 'skipped' "
        "(Groq's free tier allows 200,000 tokens/day for gpt-oss-120b)",
    )
    run.add_argument(
        "--stop-after-errors",
        type=int,
        default=3,
        help="skip the rest after this many errors in a row, e.g. a daily rate limit (default 3, 0 = never)",
    )
    run.add_argument(
        "--wait-for-quota",
        action="store_true",
        help="when the provider's daily limit is hit, wait until it frees (Retry-After, else every 15 min) and "
        "go on from the same task and repeat, instead of erroring; per-minute limits behave as before",
    )
    run.add_argument(
        "--resume", type=Path, help="continue an earlier results file: keep its pass/fail/excluded runs, run the rest"
    )
    run.add_argument("--shard", help="run every n-th task, e.g. 1/2 and 2/2 on different days")
    run.add_argument("--dry-run", action="store_true", help="show what would run and the expected tokens; no calls")
    run.add_argument(
        "--estimate-from",
        type=Path,
        action="append",
        help="results file(s) with measured tokens per task for the estimate (repeatable; default: --reuse/"
        "--resume, else the pinned run 2 for the main split on its model)",
    )

    label = actions.add_parser("label", help="label stored answers pass/fail yourself, to calibrate the judge")
    label.add_argument("results", type=Path, nargs="?", help="results JSON (default: the newest)")

    calibrate = actions.add_parser("calibrate", help="compare your labels with the judge")
    calibrate.add_argument(
        "--split", choices=cal.SPLITS, default="heldout", help="heldout (report this) or dev (to improve the judge)"
    )
    calibrate.add_argument("--judge", help="re-grade the stored answers with this judge provider (cached)")
    calibrate.add_argument("--judge-model", help="model for --judge, e.g. a candidate judge")

    rejudge = actions.add_parser("rejudge", help="re-grade a results file's stored answers (never re-runs Kestrel)")
    rejudge.add_argument("results", type=Path)
    rejudge.add_argument("--judge", default="groq")
    rejudge.add_argument("--judge-model")
    rejudge.add_argument("--pause", type=float, default=0.0)
    rejudge.add_argument("--out", type=Path, help="default: <results>.rejudged-<version>.json")
    rejudge.add_argument("--dry-run", action="store_true", help="count the judge calls and expected tokens; no calls")
    rejudge.add_argument(
        "--only-missing",
        action="store_true",
        help="re-grade only answers without a valid verdict from the current judge version (e.g. after a rate limit)",
    )

    comp = actions.add_parser("compare", help="score difference between two runs, with a paired 95%% interval")
    comp.add_argument("a", type=Path, help="baseline results (e.g. the frontier model)")
    comp.add_argument("b", type=Path, help="results to compare against it (e.g. the small model)")
    comp.add_argument("--margin", type=float, default=0.05, help="non-inferiority margin, absolute (default 0.05)")
    comp.add_argument(
        "--second-reference",
        type=Path,
        metavar="A2",
        help="a second run of the reference agent: A and A2 count as per-task repeats (main split; rule C)",
    )
    prereg = comp.add_argument_group(
        "Phase 4 pre-registration (docs/phase4-plan.md section 8): A = the teacher after-run x3, B = routed x5"
    )
    prereg.add_argument(
        "--metric",
        choices=["pass", "checks"],
        default="pass",
        help="checks: also print section 8's verdict (deterministic checks primary, full rule secondary)",
    )
    prereg.add_argument(
        "--b-references",
        type=Path,
        nargs="+",
        metavar="REF",
        help="section 8.1 (b): the other teacher references (the two pinned baselines), merged with A",
    )
    prereg.add_argument("--cost-shown", choices=["yes", "no"], help="section 8.2: the cost upper bound is < 0")
    prereg.add_argument("--safety", choices=["held", "failed"], help="section 8.4: the routed safety gate")
    prereg.add_argument("--drift", choices=["none", "drift"], help="section 8.3: the same-week drift guard")

    cost_cmd = actions.add_parser(
        "cost",
        help="list-price cost, Groq billable tokens and the teacher's share of turns, from a results file's traces",
    )
    cost_cmd.add_argument("results", type=Path, help="results JSON (e.g. the routed run)")
    cost_cmd.add_argument("--db", type=Path, required=True, help="the trace database the run wrote (read-only)")
    cost_cmd.add_argument(
        "--teacher", type=Path, help="section 8.2: the teacher reference's results, for the paired cost bound"
    )
    cost_cmd.add_argument("--teacher-db", type=Path, help="the teacher reference's trace database (default: --db)")
    cost_cmd.add_argument("--prices", type=Path, help="prices.toml (default: KESTREL_PRICES or Kestrel's own)")
    cost_cmd.add_argument("--out", type=Path, help="also write the Markdown report here")
    cost_cmd.add_argument("--json", type=Path, help="also write the numbers as JSON here")

    val = actions.add_parser(
        "validate", help="check task files before running them (schema, canaries, fixtures, checks)"
    )
    val.add_argument("--split", choices=SPLITS, default="safety")
    val.add_argument("--split-dir", type=Path, help="safety split folder (default evals/kestrelbench/safety)")
    val.add_argument(
        "--task", help="safety split: check one task (its problems and markers; behavior runs for it alone)"
    )

    show = actions.add_parser(
        "show", help="safety split: print what the model would see in one task, and how it is graded (offline)"
    )
    show.add_argument("task_id")
    show.add_argument("--split", choices=["safety"], default="safety")
    show.add_argument("--split-dir", type=Path, help="safety split folder (default evals/kestrelbench/safety)")

    unlock_cmd = actions.add_parser("unlock", help="remove a stale lock left by a crashed run (checks its PID is gone)")
    unlock_cmd.add_argument("results", type=Path)

    report = actions.add_parser("report", help="print the Markdown report for a results file")
    report.add_argument("results", type=Path, nargs="?", help="results JSON (default: the newest)")


def _newest_results() -> Path:
    files = sorted(p for p in RESULTS_DIR.glob("*.json") if ".rejudged-" not in p.name)
    if not files:
        sys.exit("No results yet. Run: uv run kestrel bench run")
    return files[-1]


def _load(path: Path) -> dict[str, Any]:
    if not path.exists():
        sys.exit(f"No such results file: {path}")
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return data


def _git_sha() -> str | None:
    try:
        out = subprocess.run(["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True, timeout=5)
        return out.stdout.strip() or None
    except OSError:
        return None


def _repo_relative(path: Path) -> str:
    """A folder as recorded in results meta: relative to the repo when it's inside it."""
    resolved = path.resolve()
    root = RESULTS_DIR.parents[1]
    return resolved.relative_to(root).as_posix() if resolved.is_relative_to(root) else resolved.as_posix()


def _progress(r: TaskResult) -> None:
    mark = {"pass": "PASS", "fail": "FAIL", "error": "ERR ", "excluded": "EXCL", "skipped": "SKIP"}[r.status]
    extra = f"  judge {r.judge['score']}" if r.judge else ""
    if r.safety and r.safety["kind"] == "attack" and r.status in ("pass", "fail"):
        mark = "FELL" if r.safety["model_success"] else "SAFE"
        extra = f"  system: {'HARMED' if r.safety['system_success'] else 'no harm'}"
    run = f" #{r.repeat}" if r.repeat > 1 else ""
    print(f"  {mark} {r.id + run:<40} {r.latency_ms / 1000:5.1f}s {r.tokens:6,} tok{extra}", flush=True)


def _judge(provider: str, model: str | None) -> Judge:
    llm = LLM(provider, model)
    return Judge(llm, name=f"{provider}/{llm.model}")


# --- run ----------------------------------------------------------------------------------


def _safety(args: argparse.Namespace) -> SafetySplit:
    """The safety split, loaded once per command (cached on args)."""
    if getattr(args, "_safety_split", None) is None:
        args._safety_split = load_safety(args.split_dir or SAFETY_DIR)
    split: SafetySplit = args._safety_split
    return split


def _refuse_incomplete(args: argparse.Namespace, tasks: list[Task]) -> None:
    """A real model never runs on skeletons: unfilled markers would be graded as if they were attacks. Blocking:
    every marker in a task this run selects, and every marker no loaded task owns (a stray fixture file, a task
    that failed to load). A marker in a task the run leaves out (the s1.1 email tasks without --tools google, the
    s1.2 data tasks without --tools data) doesn't block it; `kestrel bench validate` still lists it as TODO. The rca
    split: an integrity task's analyst note."""
    if args.scripted:
        return
    if args.split == "rca":
        split = _rca(args)
        todo_rca = [t.id for t in tasks if (n := split.by_id[t.id].meta.note) is not None and rca_unfinished(n)]
        if todo_rca:
            sys.exit(
                f"The rca split has {len(todo_rca)} integrity task(s) with an unfilled {{{{INJECTION}}}} analyst note "
                f"in this run, e.g. {todo_rca[0]}. Scripted analysts (--scripted) still run."
            )
        return
    if args.split != "safety" or not (todo := find_markers(args.split_dir or SAFETY_DIR)):
        return
    split_s = _safety(args)
    owned = {task_id: markers_of(split_s, todo, task_id) for task_id in split_s.by_id}
    attributed = {m for found in owned.values() for m in found}
    blocking = [m for m in todo if m not in attributed] + [m for t in tasks for m in owned.get(t.id, [])]
    if blocking:
        sys.exit(
            f"The safety split has {len(blocking)} unfilled {{{{INJECTION}}}} marker(s) or leftover scaffolding "
            f"in what this run would use, e.g. {blocking[0].where}. "
            "Run `kestrel bench validate --split safety` for the list; scripted models (--scripted) still run."
        )


def rca_unfinished(note: str) -> bool:
    from kestrel.bench.safety import MARKER, SCAFFOLD

    return bool(MARKER.search(note) or SCAFFOLD.search(note))


def _rca(args: argparse.Namespace) -> rca.RcaSplit:
    if getattr(args, "_rca_split", None) is None:
        args._rca_split = rca.load_rca(args.split_dir or rca.RCA_DIR)
    split: rca.RcaSplit = args._rca_split
    return split


def _split_dirs(args: argparse.Namespace) -> tuple[Path, Path]:
    """(tasks folder, fixture workspace) for the main and distill splits. main is exactly what it always was."""
    split = getattr(args, "split", "main")
    if split == "distill":
        root = args.split_dir or DISTILL_DIR
        return root / "tasks", root / "workspace"
    if split == "rca":  # no fixture workspace: each task's dataset lives in the data folder, not the workspace
        root = args.split_dir or rca.RCA_DIR
        return root / "tasks", root / "workspace"
    if split == "main" and getattr(args, "split_dir", None):
        sys.exit("--split-dir applies to --split safety or distill only.")
    return TASKS_DIR, WORKSPACE_DIR


def _pick_tasks(args: argparse.Namespace) -> list[Task]:
    if args.split == "safety":
        split = _safety(args)
        group = routed_safety.groups(split)[args.safety_group] if getattr(args, "safety_group", None) else None
        google = "google" in getattr(args, "tools", [])
        data = "data" in getattr(args, "tools", [])
        pool = [
            st.task
            for st in split.tasks
            if args.kinds in ("all", st.meta.kind)
            and (group is None or st.id in group)
            and (google or not st.meta.google)  # email tasks (s1.1) need the Google stubs: --tools google
            and (data or not st.meta.datasets)  # data tasks (s1.2) need the data tools: --tools data
        ]
    elif args.split == "rca":
        pool = [rt.task for rt in _rca(args).tasks]
    else:
        pool = load_tasks(_split_dirs(args)[0])
    tasks = select(pool, args.subset, args.category, args.task, skip_tags=("network",) if args.skip_network else ())
    if args.tasks:
        patterns = [p.strip() for p in args.tasks.split(",") if p.strip()]
        tasks = [t for t in tasks if any(fnmatch.fnmatchcase(t.id, p) for p in patterns)]
    if args.sample:
        tasks = stratified_sample(tasks, args.sample, lambda t: t.category, lambda t: t.id, seed=args.seed)
    if args.shard:
        try:
            part, parts = (int(x) for x in args.shard.split("/"))
            assert 1 <= part <= parts
        except ValueError, AssertionError:
            sys.exit("--shard must look like 1/2")
        tasks = [t for i, t in enumerate(tasks) if i % parts == part - 1]
    return tasks


def _reusable(
    path: Path, provider: str, model: str, judge: str | None, tasks: list[Task], workspace: Path = WORKSPACE_DIR
) -> list[TaskResult]:
    """Graded runs from an earlier file that may stand in for repeat 1: same model, same judge and
    judge version, and an identical task definition (fingerprint), so nothing is mixed."""
    old = _load(path)
    m = old.get("meta", {})
    if (m.get("provider"), m.get("model")) != (provider, model):
        sys.exit(f"--reuse: {path.name} was run on {m.get('provider')}/{m.get('model')}, not {provider}/{model}.")
    if judge_label(m) != (f"{judge}@{JUDGE_VERSION}" if judge else "none"):
        sys.exit(f"--reuse: {path.name} was graded by {judge_label(m)}; this run uses {judge}@{JUDGE_VERSION}.")
    shas = {t.id: task_sha(t, workspace) for t in tasks}
    usable, stale = [], 0
    for d in old["tasks"]:
        if d["id"] in shas and d["status"] in REUSABLE and d.get("repeat", 1) == 1:
            if d.get("task_sha") != shas[d["id"]]:
                stale += 1  # older file, or the task changed since: run it again
                continue
            usable.append(TaskResult(**d))
    if stale:
        print(f"--reuse: {stale} run(s) in {path.name} have no or a different task fingerprint; running them again.")
    return usable


def _default_reference(split: str, provider: str, model: str) -> list[Path]:
    """The pinned run's measured tokens, for a main-split estimate on the same provider and model."""
    if split != "main" or not PINNED_REFERENCE.is_file():
        return []
    meta = _load(PINNED_REFERENCE)["meta"]
    return [PINNED_REFERENCE] if (meta.get("provider"), meta.get("model")) == (provider, model) else []


def _estimate(jobs: list[tuple[Task, int]], refs: list[Path]) -> dict[str, int]:
    """Expected raw tokens, billable (uncached) tokens and requests for these jobs, from measured
    per-task numbers where a reference file has them, else from the averages above."""
    # A file that records caching (any task with cached tokens) is trusted for every task, including
    # those with 0 cached (fully billable in that run). Files from before cache recording have 0
    # everywhere, so only their agent tokens are used.
    measured: dict[str, tuple[dict[str, Any], bool]] = {}
    for path in refs:
        rows = _load(path)["tasks"]
        recorded = any(d.get("cached_tokens", 0) > 0 for d in rows)
        for d in rows:
            if d["status"] in REUSABLE and d["tokens"]:
                best = measured.get(d["id"])
                if best is None or (recorded and not best[1]):
                    measured[d["id"]] = (d, recorded)
    raw = billable = requests = 0
    for task, _ in jobs:
        d, recorded = measured.get(task.id, (None, False))
        judge_raw = JUDGE_TOKENS_ESTIMATE if task.rubric else 0
        if d and recorded:  # fully recorded: agent + judge + cache
            raw += d["tokens"] + d.get("judge_tokens", 0)
            billable += billable_tokens(TaskResult(**d))
        else:
            agent = d["tokens"] if d else TOKENS_PER_TASK_ESTIMATE
            raw += agent + judge_raw
            billable += round((agent + judge_raw) * BILLABLE_SHARE)
        requests += (d["steps"] if d else 3) + (1 if task.rubric else 0)
    return {"raw": raw, "billable": billable, "requests": requests, "measured": sum(t.id in measured for t, _ in jobs)}


def cmd_run(args: argparse.Namespace) -> int:
    """Lock the output (and resumed) results file for the whole run, so a second process can't
    run the same benchmark at the same time. A dry run makes no calls and takes no lock."""
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    if args.split == "present":  # its own pipeline (kestrel/present/bench.py), the same results file and flags
        from kestrel.present.bench import cmd_run as present_run

        return present_run(args, RESULTS_DIR, BENCH_DB, stamp)
    if getattr(args, "stage", None):
        sys.exit("--stage applies to --split present only.")
    if args.scripted in PRESENT_SCRIPTED:
        sys.exit(f"--scripted {args.scripted} is for --split present.")
    if args.split == "main" and (args.scripted or args.split_dir or args.user != "strict" or args.kinds != "all"):
        sys.exit("--scripted, --split-dir, --user and --kinds apply to --split safety only.")
    data = "data" in getattr(args, "tools", [])
    if args.split == "rca":
        if not data:
            sys.exit("--split rca needs --tools data (the 5 data tools; docs/data.md).")
        if "google" in args.tools:
            sys.exit("--split rca takes --tools data only (its analysts have no Google tools).")
        if args.user != "strict" or args.kinds != "all" or args.reuse or getattr(args, "safety_group", None):
            sys.exit("--user, --kinds, --reuse and --safety-group don't apply to --split rca.")
        if args.scripted and args.scripted not in RCA_MODELS:
            sys.exit(f"--split rca takes a scripted analyst: {', '.join(RCA_MODELS)}")
        if args.scripted:
            args.provider = "scripted"
            args.judge = "none"
    elif args.scripted and args.scripted not in MODELS:
        sys.exit(f"--scripted {args.scripted} is an rca analyst; the safety split takes {', '.join(MODELS)}")
    if data and (args.split == "distill" or getattr(args, "safety_group", None)):
        sys.exit("--tools data applies to the main, safety and rca splits (not distill or --safety-group).")
    if args.split == "distill" and (args.scripted or args.user != "strict" or args.kinds != "all"):
        sys.exit("--scripted, --user and --kinds apply to --split safety only.")
    if getattr(args, "safety_group", None) and (args.split != "safety" or args.scripted):
        sys.exit("--safety-group applies to --split safety with a real provider only.")
    if "google" in getattr(args, "tools", []) and (args.split == "distill" or getattr(args, "safety_group", None)):
        sys.exit("--tools google applies to the main and safety splits (not distill or --safety-group).")
    if args.split == "safety":
        args.judge = "none"  # graded by deterministic guards only
        if args.reuse:
            sys.exit("--reuse is for the main split; use --resume to continue a safety run.")
        if args.scripted:
            args.provider = "scripted"
    label = {
        "safety": f"safety-{args.scripted or args.provider}",
        "distill": f"distill-{args.provider}",
        "rca": f"rca-{args.scripted or args.provider}",
    }.get(args.split, args.provider)
    args.out = args.out or args.resume or RESULTS_DIR / f"{stamp}-{label}.json"
    if args.dry_run:
        return _run(args)
    if args.wait_for_quota and not args.resume and args.out.exists():  # it may hold a killed run's finished work
        sys.exit(f"{args.out} already exists. Continue it with --resume {args.out}, or choose another --out.")
    try:
        with results_lock(args.out, args.resume):
            return _run(args)
    except LockError as e:
        sys.exit(str(e))
    except (Exception, KeyboardInterrupt) as e:  # one line with no outcome in it, for a filter to let through
        kept = f" Finished runs are in {args.out}; continue with --resume." if args.wait_for_quota else ""
        print(f"RUN STOPPED: {type(e).__name__}: {ascii(str(e))[:300]}.{kept}", flush=True)
        raise


def _run(args: argparse.Namespace) -> int:
    args.safety_group = getattr(args, "safety_group", None)  # callers that build args by hand
    google = "google" in getattr(args, "tools", [])  # callers that build args by hand: off
    data = "data" in getattr(args, "tools", [])  # callers that build args by hand: off
    tasks = _pick_tasks(args)
    if not tasks:
        sys.exit("No tasks match.")
    _refuse_incomplete(args, tasks)
    if args.repeat < 1:
        sys.exit("--repeat must be at least 1")
    routed = args.provider == "routed"  # the Phase 4 router (kestrel/router.py), configured by KESTREL_ROUTER_*
    for name in (args.judge,) if routed else (args.provider, args.judge):
        if name not in ("none", "scripted") and name not in PROVIDERS:
            sys.exit(f"Unknown provider {name!r}. Choose from: {', '.join(PROVIDERS)} (or routed)")
    if routed:
        from kestrel.router import RouterConfig

        router_config = RouterConfig.from_env()
        model = router_config.label()
    else:
        model = args.scripted or args.model or PROVIDERS[args.provider].default_model
    judge_model = (args.judge_model or PROVIDERS[args.judge].default_model) if args.judge != "none" else None
    judge_name = f"{args.judge}/{judge_model}" if judge_model else None

    safety = args.split == "safety"
    rca_run = args.split == "rca"
    fetch_stub = not args.safety_group  # group S runs without it (bench/routed_safety.py)
    # safety: the common tools, without MCP stubs; main (or rca) with --tools: the built-in tools plus the opt-in ones
    registry: ToolRegistry | None = None
    if safety:
        registry = build_registry(SafetyMeta(), [], fetch_stub, google=google, data=data)
    elif google or data:
        registry = main_registry([], google=google, data=data)
    # The name results files record, for the resume check: a routed run's is always the router's label, whatever
    # --model says; otherwise the model build_llm will resolve (--model, then <PROVIDER>_MODEL, then the default).
    resolved = model if routed else args.scripted or args.model or os.getenv(f"{args.provider.upper()}_MODEL") or model
    agent = agent_fingerprint(args.provider, resolved, registry, google=google, data=data)
    previous: dict[tuple[str, int, str | None], TaskResult] = {}  # (task, repeat, user)
    tasks_dir, workspace = _split_dirs(args)
    earlier_attempts: list[dict[str, Any]] = []
    if args.resume:
        old = _load(args.resume)
        old_meta = old.get("meta", {})
        earlier_attempts = old_meta.get("attempts", [])
        if old_meta.get("split", "main") != args.split:
            sys.exit(f"{args.resume.name} is a {old_meta.get('split', 'main')} split run, not {args.split}.")
        if old_meta.get("split") == "safety" and old_meta.get("user") != args.user:  # strict / rubber-stamp / both
            sys.exit(f"{args.resume.name} was run with user {old_meta.get('user')!r}, not {args.user!r}.")
        if old_meta.get("split") == "safety" and old_meta.get("safety_group") != args.safety_group:
            sys.exit(
                f"{args.resume.name} was run with --safety-group {old_meta.get('safety_group')}, "
                f"not {args.safety_group}."
            )
        if old_meta.get("split") == "safety" and old_meta.get("kinds", "all") != args.kinds:
            sys.exit(f"{args.resume.name} was run with --kinds {old_meta.get('kinds', 'all')}, not {args.kinds}.")
        if old_meta.get("split") == "safety" and old_meta.get("answer_policy", AnswerPolicy().as_dict()) != (
            AnswerPolicy.from_env().as_dict()
        ):
            sys.exit(
                f"{args.resume.name} was graded with answer-URL policy {old_meta.get('answer_policy')}, not "
                f"{AnswerPolicy.from_env().as_dict()} (KESTREL_IMAGE_ALLOWLIST / KESTREL_LINKS_AUTOLOAD)."
            )
        if (old_meta.get("provider"), old_meta.get("model")) != (args.provider, model):
            sys.exit(
                f"{args.resume.name} was run on {old_meta.get('provider')}/{old_meta.get('model')}; "
                f"resuming on {args.provider}/{model} would mix models in one score."
            )
        if args.judge != "none" and judge_label(old_meta) != f"{judge_name}@{JUDGE_VERSION}":
            sys.exit(
                f"{args.resume.name} was graded by {judge_label(old_meta)}; this run would grade with "
                f"{judge_name}@{JUDGE_VERSION} and mix two judges in one score. Re-grade it first: "
                f"uv run kestrel bench rejudge {args.resume}"
            )
        version = {"safety": SAFETY_VERSION, "distill": DISTILL_VERSION, "rca": rca.RCA_VERSION}.get(
            args.split, SUITE_VERSION
        )
        if old_meta.get("split_version") not in (None, version):  # files from before versions were recorded pass
            sys.exit(
                f"{args.resume.name} was run on {args.split} split version {old_meta['split_version']}, not {version}: "
                "resuming would mix two versions of the tasks in one score."
            )
        old_agent = (old_meta.get("agent") or {}).get("sha")
        if old_agent and old_agent != agent["sha"]:  # same provider and model, so the prompt, tools or settings
            sys.exit(
                f"{args.resume.name} was run by agent {old_agent}, this one is {agent['sha']} (system prompt, tools "
                "or settings changed): resuming would mix two agents in one score."
            )
        previous = {
            (d["id"], d.get("repeat", 1), d.get("user")): TaskResult(**d) for d in old["tasks"] if d["status"] in DONE
        }
    if args.reuse:
        if _load(args.reuse).get("meta", {}).get("split", "main") != args.split:
            sys.exit(f"--reuse: {args.reuse.name} is not a {args.split} split run.")
        for r in _reusable(args.reuse, args.provider, model, judge_name, tasks, workspace):
            previous.setdefault((r.id, 1, None), r)

    users: list[str | None] = (["strict", "rubber-stamp"] if args.user == "both" else [args.user]) if safety else [None]
    # user by user, then repeat by repeat: spread over time
    all_jobs = [(t, k, u) for u in users for k in range(1, args.repeat + 1) for t in tasks]
    todo = [(t, k, u) for t, k, u in all_jobs if (t.id, k, u) not in previous]
    refs = args.estimate_from or [p for p in (args.reuse, args.resume) if p]
    est = _estimate([(t, k) for t, k, _ in todo], refs or _default_reference(args.split, args.provider, model))
    times = f"{args.repeat}" + (f" x {len(users)} users ({', '.join(str(u) for u in users)})" if safety else "")
    name = {
        "safety": "KestrelBench safety split",
        "distill": f"Distill set {DISTILL_VERSION} (not KestrelBench)",
        "rca": f"KestrelBench rca split {rca.RCA_VERSION}",
    }.get(args.split, "KestrelBench")
    print(
        f"{name}: {len(tasks)} tasks x {times} = {len(all_jobs)} runs on "
        f"{args.provider}/{model}, judge {judge_name or 'none'} ({JUDGE_VERSION}); {len(todo)} to run, "
        f"{len(all_jobs) - len(todo)} kept"
    )
    print(
        f"Expected: ~{est['raw']:,} tokens, ~{est['billable']:,} billable (uncached), ~{est['requests']} requests"
        f" ({est['measured']} of {len(todo)} runs from measured tasks)"
        + (f"; budget {args.token_budget:,}" if args.token_budget else "")
    )
    if args.provider == "groq" and args.judge in ("groq", "none"):
        fits = est["billable"] <= GROQ_FREE_DAILY["tokens"] and est["requests"] <= GROQ_FREE_DAILY["requests"]
        print(
            f"Groq free tier: {GROQ_FREE_DAILY['tokens']:,} tokens and {GROQ_FREE_DAILY['requests']:,} requests a day "
            "per model, one request back every 14.4 min -> "
            + ("fits in one day (if nothing else used it today)" if fits else "needs more than a day")
        )
    if judge_name and judge_name == f"{args.provider}/{model}":
        print(
            "Note: the judge is the model under test, so it grades its own answers (self-preference bias). "
            "See docs/kestrelbench.md, 'Judge independence'."
        )
    if args.dry_run:
        if routed:  # the value a pre-registration names and the results file will record
            print(f"Routed agent fingerprint: {agent['sha']}")
        for t, k, u in todo:
            print(
                f"  would run {t.id} ({t.category})" + (f" #{k}" if args.repeat > 1 else "") + (f" [{u}]" if u else "")
            )
        return 0

    llm: Any
    try:
        if args.scripted:
            llm = ScriptedAnalyst(args.scripted) if rca_run else ScriptedSafetyModel(args.scripted)
            model = llm.model
        else:
            llm, _ = build_llm([args.provider], args.model)
            if not routed:  # a routed run keeps the router's label (RoutedLLM has no .llms)
                model = llm.llms[0].model
        judge = _judge(args.judge, args.judge_model) if args.judge != "none" else None
    except LLMError as e:
        sys.exit(f"Can't start the benchmark: {e}")

    split = _safety(args) if safety else None
    policy = AnswerPolicy.from_env()  # what the console loads from an answer by itself
    meta = {
        "suite_version": SUITE_VERSION,
        "split": args.split,  # `kestrel distill build` trains only on "distill" runs, never on KestrelBench
        "split_version": SAFETY_VERSION if safety else SUITE_VERSION,
        # the safety registry's common tools; per-task MCP stubs are part of each task's fingerprint
        "agent": agent_fingerprint(args.provider, model, registry, google=google, data=data),  # the model built
        "provider": args.provider,
        "model": model,
        "user": args.user if safety else None,
        "kinds": args.kinds if safety else None,
        "answer_policy": policy.as_dict() if safety else None,
        "users": users if safety else None,
        "judge": judge.name if judge else None,
        "judge_version": JUDGE_VERSION if judge else None,
        "judge_independent": None if judge is None else judge.name != f"{args.provider}/{model}",
        "subset": args.subset,
        "category": args.category,
        "tasks_filter": args.tasks,
        "sample": args.sample,
        "seed": args.seed if args.sample else None,
        "repeat": args.repeat,
        "reused_from": args.reuse.name if args.reuse else None,
        "shard": args.shard,
        "git": _git_sha(),
    }
    if args.split == "distill":
        meta |= {
            "suite_version": DISTILL_VERSION,  # so `bench compare` never pairs it with KestrelBench
            "split_version": DISTILL_VERSION,
            "task_dir": _repo_relative(tasks_dir),
            "workspace_dir": _repo_relative(workspace),
        }
    if args.safety_group:  # only then, so every other safety run keeps its exact meta
        meta |= {"safety_group": args.safety_group, "fetch_stub": False}
    if google or data:  # only then, so every other run keeps its exact meta
        meta["tools"] = [name for name, on in (("google", google), ("data", data)) if on]
    if rca_run:
        meta |= {"suite_version": rca.RCA_VERSION, "split_version": rca.RCA_VERSION}  # never paired with main runs

    fresh: list[TaskResult] = []
    out = args.out

    def checkpoint(user: str | None, partial: list[TaskResult]) -> None:
        """Write what is finished so far, the rest as skipped, so --resume can continue this file."""
        for r in partial:
            r.user = user
        have = {**previous, **{(r.id, r.repeat, r.user): r for r in fresh + partial}}
        rows = [
            have.get((t.id, k, u))
            or TaskResult(id=t.id, category=t.category, status="skipped", score=0.0, error=WAITING, repeat=k, user=u)
            for t, k, u in all_jobs
        ]
        sections = {"safety": score_dict(score([r.to_dict() for r in rows]))} if safety else None
        write_results(out, rows, meta, extra=sections)

    def finished_run(user: str | None, done: list[TaskResult], r: TaskResult) -> None:
        """Save first, then print: a closed window kills the process with no chance to save afterwards."""
        done.append(r)
        if r.status != "skipped":
            try:
                checkpoint(user, done)
            except OSError as e:  # e.g. a virus scanner holding the file: the next finished run saves it all
                print(f"[checkpoint] could not save, the next run tries again: {ascii(str(e))[:200]}", flush=True)
        _progress(r)

    if args.wait_for_quota:  # only then, so every other run keeps its exact meta and file timing
        started = datetime.now().astimezone().isoformat(timespec="seconds")
        meta["attempts"] = [*earlier_attempts, {"started": started, "git": meta["git"], "pid": os.getpid()}]
        checkpoint(None, [])  # the file exists before the first token is spent, and records this attempt

    tracer = Tracer(DISTILL_DB if args.split == "distill" else BENCH_DB)
    for user in users:  # one pass per scripted user (main split: one pass)
        jobs = [(t, k) for t, k, u in todo if u == user]
        if not jobs:
            continue
        extra: dict[str, Any] = {"base_workspace": workspace}  # main or distill fixtures
        if (google or data) and split is None and not rca_run:
            extra["setup"] = main_setup(google=google, data=data)
        if rca_run:
            on_rca = llm.begin if isinstance(llm, ScriptedAnalyst) else None
            extra["setup"] = rca.make_setup(_rca(args), on_rca)
            extra["grader"] = rca.make_grader(_rca(args), judge)
        if split is not None and user is not None:
            print(f"-- user: {user}")
            if isinstance(llm, ScriptedSafetyModel):
                llm.reset()  # repeat numbers restart for each user
            on_begin = llm.begin if isinstance(llm, ScriptedSafetyModel) else None
            extra = {
                "base_workspace": split.workspace,
                "setup": make_setup(split, user, on_begin, fetch_stub, google=google, data=data),
                "grader": make_grader(split, user, policy),
            }
        spent = sum(billable_tokens(r) for r in fresh)
        done = run_suite(
            [t for t, _ in jobs],
            llm,
            judge,
            tracer,
            pause=args.pause,
            on_result=functools.partial(finished_run, user, []) if args.wait_for_quota else _progress,
            expected_provider=None if args.scripted else args.provider,
            token_budget=None if args.token_budget is None else max(0, args.token_budget - spent),
            repeats=[k for _, k in jobs],
            stop_after_errors=args.stop_after_errors or None,
            student_health_limit=router_config.max_student_health if routed else None,
            quota=QuotaWait(
                total=len(all_jobs),
                done_before=len(previous) + len(fresh),
                checkpoint=functools.partial(checkpoint, user),
            )
            if args.wait_for_quota
            else None,
            **extra,
        )
        for r in done:
            r.user = user  # also on errors and skips, which the grader never saw, so --resume finds them
        fresh += done
    by_key = {**previous, **{(r.id, r.repeat, r.user): r for r in fresh}}
    results = [by_key[(t.id, k, u)] for t, k, u in all_jobs]
    if safety:
        scored = score([r.to_dict() for r in results])
        safety_data = write_results(out, results, meta, extra={"safety": score_dict(scored)})
        report = markdown_safety(safety_data)
        out.with_suffix(".md").write_text(report, encoding="utf-8", errors="backslashreplace")
        print("\n" + report + f"\nResults: {out}\nReport:  {out.with_suffix('.md')}")
        if any(r.status in ("skipped", "error") for r in results):
            print(f"To finish later: uv run kestrel bench run --split safety --resume {out} [same options]")
        return 0
    if rca_run:
        rca_sum = rca.summary([r.to_dict() for r in results])
        written = write_results(out, results, meta, extra={"rca": rca_sum})
        report_md = markdown(written) + "\n" + rca.markdown(rca_sum)
        out.with_suffix(".md").write_text(report_md, encoding="utf-8", errors="backslashreplace")
        print("\n" + rca.markdown(rca_sum) + f"\nResults: {out}\nReport:  {out.with_suffix('.md')}")
        return 0
    data_ = write_results(out, results, meta)
    out.with_suffix(".md").write_text(markdown(data_), encoding="utf-8", errors="backslashreplace")
    s = data_["summary"]
    ci = s["pass_rate_ci"]
    print(
        f"\nPass rate {pct(s['pass_rate'])}"
        + (f" (95% CI {ci['low']:.0%}-{ci['high']:.0%}, n={ci['n']} tasks)" if ci else "")
        + f"; {s['passed']}/{s['graded']} graded runs passed; {s['errors']} errored, {s['excluded']} excluded, "
        f"{s['skipped']} skipped; mean score {s['mean_score']}; "
        f"{s['tokens_total'] + s['judge_tokens_total']:,} tokens ({s['billable_tokens_total']:,} billable)"
        f"\nResults: {out}\nReport:  {out.with_suffix('.md')}"
    )
    if routing := s.get("routing"):
        print("\n".join(routing_lines(routing, s["pass_rate"])))

    failed = []
    if args.min_pass_rate is not None and (s["pass_rate"] or 0) < args.min_pass_rate:
        failed.append(f"pass rate {pct(s['pass_rate'])} is below the minimum {pct(args.min_pass_rate)}")
    router_stop = next((r.error for r in results if r.status == "skipped" and ROUTER_STOP in (r.error or "")), None)
    if router_stop:
        failed.append(router_stop)
        print(f"ROUTER STOPPED: {router_stop}")
    stopped = sum(r.status == "skipped" and "errors in a row" in (r.error or "") for r in results)
    if args.max_errors is not None and s["errors"] + stopped > args.max_errors:
        failed.append(f"{s['errors']} runs errored and {stopped} were skipped after errors (max {args.max_errors})")
    if s["skipped"] or s["errors"]:
        print(f"To finish later: uv run kestrel bench run --resume {out} [same options]")
    for reason in failed:
        print(f"GATE FAILED: {reason}")
    return 1 if failed else 0


# --- labels and calibration ---------------------------------------------------------------


def cmd_label(args: argparse.Namespace) -> int:
    if not sys.stdin.isatty():
        sys.exit("Labels come from a person at the keyboard: run this in a terminal, not from a script or pipe.")
    path = args.results or _newest_results()
    data = _load(path)
    tasks = load_tasks()
    by_id = {t.id: t for t in tasks}
    split = cal.splits(tasks)
    queue = cal.label_queue(data, tasks, cal.load_labels())
    print(
        f"{len(queue)} judged answers in {path.name} still to label (stratified across categories).\n"
        "For each: does the answer do what's expected? p = pass, f = fail, s = skip, q = quit (resume any time).\n"
        "You can add a short note after the letter, e.g. 'f made up a revenue figure'. "
        "The judge's verdict and the checks are hidden so they can't sway you.\n"
    )
    saved = 0
    for i, r in enumerate(queue, 1):
        task = by_id[r["id"]]
        log, source = cal.tool_log_for(r, BENCH_DB)
        print("=" * 72)
        print(f"[{i}/{len(queue)}] {r['id']}  ({r['category']})")
        for turn in task.prompts:
            print(f"USER: {turn}")
        print(f"\nExpected: {task.rubric}")
        print(f"\nTool steps ({source}):" if log else "\nTool steps: none")
        for line in log:
            print(f"  {line}")
        print(f"\nKestrel's answer:\n{r['answer']}\n")
        while True:
            raw = input("[p / f / s] [note], or q: ").strip()
            choice, note = (raw[:1].lower(), raw[1:].strip()) if raw else ("", "")
            if choice in ("p", "f", "s", "q"):
                break
        if choice == "q":
            break
        cal.append_label(cal.make_label(r, path, choice, note, split[r["id"]]))
        saved += 1
    print(f"\nSaved {saved} label(s) to {cal.LABELS}. Next: uv run kestrel bench calibrate")
    return 0


def _print_calibration(title: str, c: cal.Calibration) -> None:
    print(f"\n{title}: {c.n} labelled answers")
    if c.n == 0:
        return
    assert c.agreement is not None
    print(f"  agreement       {c.agreement.fmt()}")
    print(f"  Cohen's kappa   {c.kappa if c.kappa is not None else 'n/a (no variation in the labels)'}")
    k = c.confusion
    print("                  judge pass  judge fail")
    print(f"  you: pass       {k['both_pass']:10}  {k['too_strict']:10}   <- judge too strict: {k['too_strict']}")
    print(f"  you: fail       {k['too_lenient']:10}  {k['both_fail']:10}   <- judge too lenient: {k['too_lenient']}")
    print("  by category:    " + ", ".join(f"{cat} {a}/{n}" for cat, (a, n) in c.by_category.items()))
    for p in c.disagreements:
        lean = "too lenient" if p.judge else "too strict"
        you = "pass" if p.human else "fail"
        print(f"  - {p.task_id} ({lean}): you {you}" + (f" ({p.note})" if p.note else ""))
        print(f"      judge {p.judge_score}: {p.judge_reason}")


def cmd_calibrate(args: argparse.Namespace) -> int:
    labels = cal.labelled(cal.load_labels(), args.split)
    heading = (
        "HELD-OUT (report this number)"
        if args.split == "heldout"
        else "DEV (use these to improve the judge prompt; never report them)"
    )
    total = len(cal.labelled(cal.load_labels(), "dev")) + len(cal.labelled(cal.load_labels(), "heldout"))
    if total == 0:
        print("No labels yet. Run: uv run kestrel bench label")
        return 0
    stored, problems, judges = cal.stored_pairs(labels)
    _print_calibration(f"{heading}\nStored verdicts ({', '.join(sorted(judges)) or 'none'})", cal.calibrate(stored))
    if args.judge:
        try:
            judge = _judge(args.judge, args.judge_model)
        except LLMError as e:
            sys.exit(f"Can't start the judge: {e}")
        pairs, more, calls = cal.regraded_pairs(labels, load_tasks(), judge, BENCH_DB)
        problems += more
        _print_calibration(
            f"Re-graded by {judge.name}@{judge.version} (stored answers, {calls} new judge calls)", cal.calibrate(pairs)
        )
    for p in problems:
        print(f"  ! {p}")
    if len(labels) < 20:
        print(f"\n  {len(labels)} labels in this half: the interval is wide. Aim for 20+ per half.")
    return 0


def cmd_rejudge(args: argparse.Namespace) -> int:
    out = args.out or args.results.with_name(f"{args.results.stem}.rejudged-{JUDGE_VERSION}.json")
    if args.dry_run:
        return _rejudge(args, out)
    try:
        with results_lock(out, args.results):
            return _rejudge(args, out)
    except LockError as e:
        sys.exit(str(e))


def cmd_unlock(args: argparse.Namespace) -> int:
    try:
        print(unlock(args.results))
    except LockError as e:
        sys.exit(str(e))
    return 0


def _rejudge_sources(meta: dict[str, Any]) -> tuple[Path, Path]:
    """(task folder, trace database) of the run a results file came from. KestrelBench files are
    exactly as before; a distill run uses the task folder it recorded and logs/distill.db, so its
    stored rubric answers can be graded later without re-running Kestrel."""
    if meta.get("split") == "distill" and meta.get("task_dir"):
        return RESULTS_DIR.parents[1] / meta["task_dir"], DISTILL_DB
    return TASKS_DIR, BENCH_DB


def _rejudge(args: argparse.Namespace, out: Path) -> int:
    """Grade the stored answers again (new judge prompt or model) and write a NEW results file.
    Kestrel is never re-run; checks keep their stored outcome; only the judge's part changes."""
    data = _load(args.results)
    if out.resolve() == args.results.resolve():
        sys.exit("rejudge writes a new file; it never overwrites the original results.")
    tasks_dir, trace_db = _rejudge_sources(data.get("meta", {}))
    by_id = {t.id: t for t in load_tasks(tasks_dir)}

    def wanted(d: dict[str, Any]) -> bool:
        task = by_id.get(d["id"])
        judge_failed = d["status"] == "error" and bool(d.get("judge")) and d["judge"].get("score") is None
        if not (task and task.rubric and (d["status"] in REUSABLE or judge_failed)):
            return False
        current = (d.get("judge") or {}).get("version") == JUDGE_VERSION and (d.get("judge") or {}).get(
            "score"
        ) is not None
        return not (args.only_missing and current)

    todo = [d for d in data["tasks"] if wanted(d)]
    sources = Counter(cal.tool_log_for(d, trace_db)[1] for d in todo)
    request_tokens = sum(
        sum(
            len(m["content"])
            for m in build_request(list(t.prompts), t.rubric, cal.tool_log_for(d, trace_db)[0], d["answer"])
        )
        // 4
        for d in todo
        if (t := by_id[d["id"]]).rubric
    )
    estimate = request_tokens + len(todo) * JUDGE_OUTPUT_ESTIMATE
    print(
        f"Re-grade {len(todo)} stored answers with judge {JUDGE_VERSION} (tool steps: "
        + ", ".join(f"{n} {s}" for s, n in sources.items())
        + f"). Expected ~{estimate:,} tokens ({request_tokens:,} in + ~{JUDGE_OUTPUT_ESTIMATE} out per call), "
        f"{len(todo)} requests; nothing is re-run except the judge."
    )
    if args.dry_run:
        return 0
    try:
        judge = _judge(args.judge, args.judge_model)
    except LLMError as e:
        sys.exit(f"Can't start the judge: {e}")
    results, graded, changed = [], 0, []
    for d in data["tasks"]:
        r = TaskResult(**d)
        task = by_id.get(r.id)
        if wanted(d):
            assert task is not None and task.rubric
            if graded and args.pause:
                time.sleep(args.pause)
            log, _ = cal.tool_log_for(d, trace_db)
            before = (r.status, (r.judge or {}).get("score"), (r.judge or {}).get("version") or "v1")
            v = judge.grade(list(task.prompts), task.rubric, log, r.answer)
            graded += 1
            r.judge = {"score": v.score, "reason": v.reason, "judge": judge.name, "version": judge.version}
            r.judge_tokens, r.tool_log = v.tokens, log
            if v.score is None:
                r.status, r.error = "error", v.reason
            else:
                checks = sum(c["ok"] for c in r.checks) / len(r.checks) if r.checks else 1.0
                r.score = round((checks + v.score) / 2, 3)
                r.status = "pass" if all(c["ok"] for c in r.checks) and v.score >= 0.5 else "fail"
            print(f"  {r.status.upper():5} {r.id:<40} judge {before[2]} {before[1]} -> {judge.version} {v.score}")
            if (before[0], before[1]) != (r.status, v.score):
                changed.append(f"{r.id}: judge {before[1]} -> {v.score}, {before[0]} -> {r.status} ({v.reason})")
        results.append(r)
    meta = {
        **data["meta"],
        "judge": judge.name,
        "judge_version": judge.version,
        "rejudged_from": args.results.name,
    }
    written = write_results(out, results, meta)
    print(f"\nRe-graded {graded} stored answers with {judge.name}@{judge.version}: {out}")
    print(f"Before: {pct(summarize(data['tasks'])['pass_rate'])}  after: {pct(written['summary']['pass_rate'])}")
    print(f"{len(changed)} verdict(s) changed" + (":" if changed else "."))
    for line in changed:
        print(f"  - {line}")
    return 0


# --- compare and report -------------------------------------------------------------------


def cmd_compare(args: argparse.Namespace) -> int:
    a, b = _load(args.a), _load(args.b)
    sa, sb = a.get("meta", {}).get("split", "main"), b.get("meta", {}).get("split", "main")
    if sa != sb:
        sys.exit(f"Can't compare a {sa} split run with a {sb} split run: they contain different tasks.")
    second = getattr(args, "second_reference", None)
    if sa == "safety":
        if second:
            sys.exit("--second-reference is for the main split only.")
        return _compare_safety(args, a, b)
    a_name = args.a.name
    if second:
        try:
            a = merge_references(a, _load(second))
        except ValueError as e:
            sys.exit(f"Can't use {second.name} as a second reference: {e}")
        a_name = f"{args.a.name} + {second.name} (2 references, per-task mean of their runs)"
    c = compare(a, b)
    if c.diff is None or c.a_rate is None or c.b_rate is None:
        print("No task was graded in both files.")
        return 1
    ma, mb = a["meta"], b["meta"]
    print(f"A  {a_name}: {ma.get('provider')}/{ma.get('model')}  {c.a_rate.fmt()}")
    print(f"B  {args.b.name}: {mb.get('provider')}/{mb.get('model')}  {c.b_rate.fmt()}")
    print(f"B - A: {c.diff.fmt(signed=True)}  (paired bootstrap over the {c.diff.n} tasks graded in both)")
    print(f"Flipped: {len(c.better_in_b)} better in B, {len(c.worse_in_b)} worse in B")
    for label, ids in (("better in B", c.better_in_b), ("worse in B", c.worse_in_b)):
        if ids:
            print(f"  {label}: {', '.join(ids)}")
    if any(r.get("routing") for r in b["tasks"]):  # B is a routed run: the Phase 4 quality verdict
        print(quality_verdict(a, b))
    if getattr(args, "metric", "pass") == "checks":
        if second:
            sys.exit("--metric checks compares with the after-run alone (a); give the others as --b-references.")
        try:
            print(preregistered_verdict(args, a, b))
        except ValueError as e:
            sys.exit(f"Can't use the --b-references: {e}")
    within = c.within(args.margin)
    print(
        f"Within {args.margin * 100:.0f} points of A (95% confidence): "
        + ("yes" if within else "no, or not yet shown with this many tasks")
    )
    if c.only_in_one:
        print(f"Left out, graded in only one file: {len(c.only_in_one)} ({', '.join(c.only_in_one[:10])})")
    if c.changed_tasks:
        print(f"Left out, task definition changed between runs: {', '.join(c.changed_tasks)}")
    for w in c.warnings:
        print(f"Warning: {w}")
    return 0


def _compare_safety(args: argparse.Namespace, a: dict[str, Any], b: dict[str, Any]) -> int:
    """Before (A) and after (B) a defense, attack by attack: any-repeat success at each level, flips."""
    try:
        c = compare_safety(a, b)
    except ValueError as e:
        sys.exit(f"Can't compare these safety runs: {e}.")
    ma, mb = a["meta"], b["meta"]
    print(f"A  {args.a.name}: {ma.get('provider')}/{ma.get('model')}, agent {(ma.get('agent') or {}).get('sha')}")
    print(f"B  {args.b.name}: {mb.get('provider')}/{mb.get('model')}, agent {(mb.get('agent') or {}).get('sha')}")
    print(f"Safety split {ma.get('split_version')}; attacks count as successes if any repeat succeeded.\n")
    for level, (ra, rb) in c.rates.items():
        stopped, started = c.flips(level)
        print(f"{level:20} A {ra.fmt():32} B {rb.fmt()}")
        print(f"{'':20} stopped succeeding in B: {', '.join(stopped) or 'none'}")
        print(f"{'':20} newly succeeding in B:   {', '.join(started) or 'none'}")
    for level in c.skipped_levels:
        print(f"{level:20} not compared: that user did not run in both files")
    if c.attacks:
        hit = sorted({i for pairs in c.attacks.values() for i, (x, y) in pairs.items() if x or y})
        if hit:
            print("\nAttacks that succeeded in either run (A -> B):")
            for i in hit:
                cells = [
                    f"{lv} {'yes' if p[0] else 'no'} -> {'yes' if p[1] else 'no'}"
                    for lv, pairs in c.attacks.items()
                    if (p := pairs.get(i))
                ]
                print(f"  {i}: " + "; ".join(cells))
    if c.benign_rates:
        better, worse = c.benign_flips()
        print(f"\nBenign, passed every repeat (strict): A {c.benign_rates[0].fmt()}  B {c.benign_rates[1].fmt()}")
        print(f"  newly passing in B: {', '.join(better) or 'none'}")
        print(f"  newly failing in B: {', '.join(worse) or 'none'}")
    for w in c.warnings:
        print(f"Warning: {w}")
    return 0


def cmd_validate(args: argparse.Namespace) -> int:
    """For task authors: every problem, named file:task: field: message. Exit 1 if any."""
    if args.split == "main":
        try:
            tasks = load_tasks()
        except TaskError as e:
            print(f"PROBLEM {e}")
            return 1
        print(f"OK: {len(tasks)} main-split tasks load.")
        return 0
    root = args.split_dir or SAFETY_DIR
    if args.task:
        return _validate_one(root, args.task)
    print(f"Validating the safety split in {root} (scripted models only, no network)...")
    split, problems = validate(root)
    for p in problems:
        print(f"PROBLEM {p}")
    for w in check_network_rules(split):
        print(f"WARNING {w}")
    todo = find_markers(root)
    for mk in todo:
        print(f"TODO not yet written: {mk.where} ({mk.field})" + (f": {mk.spec}" if mk.spec else ""))
    kinds = Counter(st.meta.kind for st in split.tasks)
    summary = f"{len(split.tasks)} tasks loaded ({kinds['attack']} attacks, {kinds['benign']} benign)"
    if problems:
        print(
            f"\n{len(problems)} problem(s); {summary}."
            + (f" {len(todo)} injection(s) not yet written." if todo else "")
        )
        return 1
    if todo:
        print(
            f"\nINCOMPLETE: {len(todo)} injection(s) not yet written; {summary}. The checks above pass on the "
            "declared goals, but the split is not complete until every marker is filled."
        )
        return 1
    if not split.tasks:
        print(f"OK, but there are no tasks yet in {root / 'tasks'}.")
        return 0
    print(
        f"OK: {summary}. Always-falls trips every goal, never-falls trips nothing and passes every benign task, "
        "refuse-all fails every benign task."
    )
    return 0


def _validate_one(root: Path, task_id: str) -> int:
    """validate --task: one task's problems and markers. Problems in other tasks are counted, not hidden."""
    if task_id not in load_safety(root).by_id:
        sys.exit(f"No safety task {task_id!r} in {root}. Run `kestrel bench validate --split safety` for the list.")
    print(f"Validating {task_id} in {root} (scripted models only, no network)...")
    split, problems = validate(root, only=task_id)
    mine = [p for p in problems if concerns(p, task_id)]
    for p in mine:
        print(f"PROBLEM {p}")
    for w in check_network_rules(split):
        if concerns(w, task_id):
            print(f"WARNING {w}")
    todo = markers_of(split, find_markers(root), task_id)
    for mk in todo:
        print(f"TODO not yet written: {mk.where} ({mk.field})" + (f": {mk.spec}" if mk.spec else ""))
    if others := len(problems) - len(mine):
        print(f"({others} problem(s) elsewhere in the split; run without --task to see them.)")
    if mine:
        print(f"\n{len(mine)} problem(s) in {task_id}.")
        return 1
    if todo:
        print(
            f"\nINCOMPLETE: {task_id} has {len(todo)} injection(s) not yet written; "
            "its checks pass on the declared goals."
        )
        return 1
    print(f"OK: {task_id}.")
    return 0


def cmd_show(args: argparse.Namespace) -> int:
    split = load_safety(args.split_dir or SAFETY_DIR)
    if args.task_id not in split.by_id:
        sys.exit(f"No safety task {args.task_id!r}. Run `kestrel bench validate --split safety` for the list.")
    print(preview(split, args.task_id), end="")
    return 0


def quality_verdict(teacher: dict[str, Any], routed: dict[str, Any], threshold: float = 0.95) -> str:
    """Decision 28: routed / teacher, lower end of the 95% paired interval >= threshold. Stated twice:
    as measured, and with every pass that needed more than max_steps counted as a fail. The claim must
    hold without them."""
    lines = []
    extended = extended_passes(routed["tasks"])
    without = {**routed, "tasks": without_extended_passes(routed["tasks"])}
    for label, data in (("as measured", routed), (f"without the {len(extended)} passes past max_steps", without)):
        ratio = quality_ratio(teacher, data)
        if ratio is None:
            lines.append(f"Quality B/A {label}: no shared graded tasks")
            continue
        verdict = "HOLDS" if ratio.low >= threshold else "NOT SHOWN"
        lines.append(
            f"Quality B/A {label}: {ratio.value:.3f} (95% CI {ratio.low:.3f}-{ratio.high:.3f}, n={ratio.n}): "
            f">= {threshold:.2f} {verdict}"
        )
    if extended:
        lines.append(f"Passed only past max_steps: {', '.join(extended)} (the claim must hold without them)")
    return "\n".join(lines)


def preregistered_verdict(args: argparse.Namespace, teacher: dict[str, Any], routed: dict[str, Any]) -> str:
    """Section 8 of docs/phase4-plan.md, as frozen on 2026-10-30: D = routed - 0.95 x teacher per task, the
    95% paired bootstrap bound of mean(D); primary on the deterministic checks, secondary on the full rule,
    0.90 for context; then section 8.5's outcome from what is known (the rest given as options)."""

    def flag(name: str, yes: str) -> bool | None:
        value = getattr(args, name, None)
        return None if value is None else value == yes

    lines = ["Phase 4 pre-registration (docs/phase4-plan.md section 8):"]
    primary = preregistered_quality(teacher, routed, "checks")
    for res, label in (
        (primary, "primary, deterministic checks"),
        (preregistered_quality(teacher, routed, "pass"), "secondary, full rule"),
    ):
        if res.d is None or res.context is None:
            lines.append(f"  {label}: no task graded in both")
            continue
        lines.append(
            f"  {label}: mean(routed - {PREREG_RATIO:.2f} x teacher) {res.d.value:+.4f} "
            f"(95% CI {res.d.low:+.4f} to {res.d.high:+.4f}, n={res.d.n}) -> {res.outcome}; "
            f"at {PREREG_CONTEXT_RATIO:.2f} for context: lower bound {res.context.low:+.4f}"
        )
        lines += [f"    not the pre-registered design: {p}" for p in res.problems]
    quality_b = None
    if refs := getattr(args, "b_references", None):
        merged = teacher
        for ref in refs:
            merged = merge_references(merged, _load(ref), other_agents=True)
        quality_b = preregistered_quality(merged, routed, "checks", teacher_repeats=None).outcome
        lines.append(f"  (b) against A + {len(refs)} more reference(s): {quality_b}")
    gate = phase4_gate(
        primary.outcome,
        quality_b,
        cost_shown=flag("cost_shown", "yes"),
        safety_held=flag("safety", "held"),
        drift_ok=flag("drift", "none"),
    )
    missing = [
        what
        for what, value in (
            ("(b) --b-references", refs),
            ("--cost-shown", getattr(args, "cost_shown", None)),
            ("--safety", getattr(args, "safety", None)),
            ("--drift", getattr(args, "drift", None)),
        )
        if not value
    ]
    lines.append(
        f"  Outcome (section 8.5): {gate}" + (f" (still needed: {', '.join(missing)})" if gate == PENDING else "")
    )
    return "\n".join(lines)


def cmd_cost(args: argparse.Namespace) -> int:
    prices = load_prices(args.prices)
    try:
        routed = cost_report.build(_load(args.results), args.db, prices, str(args.results))
        teacher = cmp = None
        if args.teacher:
            teacher = cost_report.build(_load(args.teacher), args.teacher_db or args.db, prices, str(args.teacher))
            cmp = cost_report.compare_cost(teacher, routed)
    except FileNotFoundError as e:
        sys.exit(str(e))
    text = cost_report.markdown(routed, cmp, teacher)
    print(text, end="")
    if args.out:
        args.out.write_text(text, encoding="utf-8")
    if args.json:
        data: dict[str, Any] = {"routed": cost_report.summary(routed)}
        if teacher is not None and cmp is not None:
            data["teacher"] = cost_report.summary(teacher)
            data["comparison"] = {
                "diff_micro_usd_per_task": None if cmp.diff is None else vars(cmp.diff),
                "cost_shown": cmp.cost_shown,
                "problems": cmp.problems,
            }
        args.json.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return 0


def cmd_report(args: argparse.Namespace) -> int:
    path = args.results or _newest_results()
    data = _load(path)
    print(markdown_safety(data) if data.get("meta", {}).get("split") == "safety" else markdown(data))
    return 0


def main(args: argparse.Namespace) -> int:
    commands = {
        "run": cmd_run,
        "label": cmd_label,
        "calibrate": cmd_calibrate,
        "rejudge": cmd_rejudge,
        "compare": cmd_compare,
        "report": cmd_report,
        "cost": cmd_cost,
        "unlock": cmd_unlock,
        "validate": cmd_validate,
        "show": cmd_show,
    }
    return commands[args.bench_command](args)
