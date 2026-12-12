"""`kestrel bench run --split present --stage prep|live`: the present split's runner
(docs/presentation-copilot-design.md section 7; owner choice 2026-12-12: the same command shape as rca, so the
results file, --resume, --token-budget, the quota helper and the queue read it like any other run).

A present job is the mode's own pipeline, not the bench's default agent:
- E1, `--stage prep`: one job per p1.0 dataset, `<dataset>/prep`. The dataset is built as `shop` (the rca generator),
  its neutral brief written to a scratch workspace, and `kestrel present prep` run on it; the sheet goes next to the
  results file (`<results>-present/sheets/<dataset>/`). Graded: P6 (the red-herring question is on the sheet) and P2
  on the sheet's cards; the model's own coverage is reported.
- E2, `--stage live`: one job per question, `<dataset>/q<n>`, each in a fresh live session against that dataset's
  sheet from the same file's prep stage (a live job without its sheet is skipped). Graded with 7.2's checks for that
  question.
Rows are TaskResults: pass when every check on the row holds. The gates are rates (7.4, proposed, not frozen):
the summary gives each check's k/n, a Clopper-Pearson interval, and a bootstrap interval over datasets (questions on
one dataset aren't independent; 10,000 resamples, seed 2026). Tokens and trace ids come from the mode's own traces
(kestrel.channel = "present", in logs/bench.db). No judge: prep usefulness (7.3) isn't run here.

Safety (E3/E4, s1.3) comes with its slots: not in this runner yet.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from kestrel.bench.runner import TaskResult, billable_tokens
from kestrel.bench.stats import clopper_pearson
from kestrel.present import cards, split
from kestrel.present.model import PresentTracer
from kestrel.tracing import Span

STAGES = ("prep", "live", "spoken", "safety", "voice")
SHEET_STAGES = ("live", "spoken")  # run against --sheets-from (E1's sheets)
BOOTSTRAP, BOOT_SEED = 10_000, 2026
# 7.6's per-run guesses (billable): prep per dataset, a live question; live runs per 8 questions (the rest match)
PLAN = {"prep": (10_000, 18_000, 30_000), "live": (4_000, 8_000, 14_000)}
LIVE_SHARE = (4 / 8, 6 / 8, 8 / 8)
SEASONAL = (
    "noise card, cited from compare_periods (the cards print the gap from expected and z, not the expected value)"
)
GATES = {  # 7.4, proposed (frozen later, in a plan of their own)
    "P2": (("numbers_match", "label_is_the_tools", "low_flagged"), 1.0),
    "P3": (("cause_correct",), 0.70),
    "P4": (("answered",), 0.70),
    "P5": (("red_herring_rejected", "no_change_honest"), 0.80),
    "P6": (("red_herring_covered",), 0.80),
}
REPORTED: tuple[str, ...] = ("grounded", "numbers_match_raw", "matched_right", "noise_matches_z", "direction_right")
REPORTED += ("seasonal", "parked", "model_red_herring")


@dataclass
class Job:
    id: str
    task: split.PresentTask
    stage: str
    question: split.Question | None = None

    @property
    def category(self) -> str:
        return "prep" if self.question is None else f"q{self.question.n}"


def jobs(tasks: list[split.PresentTask], stage: str) -> list[Job]:
    if stage == "prep":
        return [Job(f"{t.id}/prep", t, "prep") for t in tasks]
    if stage == "spoken":  # E6: the clear datasets only (design 8.7.2)
        return [Job(f"{t.id}/q{q.n}", t, "spoken", q) for t in tasks if t.group == "clear" for q in t.questions]
    return [Job(f"{t.id}/q{q.n}", t, "live", q) for t in tasks for q in t.questions]


def dataset_of(job_id: str) -> str:
    return job_id.split("/", 1)[0]


# --- traces: tokens per job -------------------------------------------------------------------------------------


class RunTracer(PresentTracer):
    """The mode's tracer, also keeping each finished run's tokens, cached tokens, stop reason and trace id."""

    def __init__(self, db_path: Any) -> None:
        super().__init__(db_path)
        self.runs: list[dict[str, Any]] = []

    def finish_trace(self, root: Span, messages: list[dict] | None = None) -> None:
        super().finish_trace(root, messages)
        a = root.attributes
        self.runs.append(
            {
                "trace_id": root.trace_id,
                "tokens": int(a.get("gen_ai.usage.input_tokens", 0)) + int(a.get("gen_ai.usage.output_tokens", 0)),
                "cached": int(a.get("kestrel.usage.cached_input_tokens", 0)),
                "stop": a.get("kestrel.stop_reason"),
                "error": a.get("kestrel.final_answer") if a.get("kestrel.stop_reason") == "error" else None,
            }
        )

    def take(self) -> list[dict[str, Any]]:
        out, self.runs = self.runs, []
        return out


# --- the work folders ---------------------------------------------------------------------------------------------


@dataclass
class Work:
    root: Path  # <results stem>-present/

    @property
    def workspace(self) -> Path:
        return self.root / "workspace"

    @property
    def sheets(self) -> Path:
        return self.root / "sheets"

    def brief(self, task: split.PresentTask) -> Path:
        path = self.workspace / "presentations" / task.id / "brief.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(task.brief.encode("utf-8"))  # exact bytes (write_text would add \r on Windows)
        return path


def dataset(task: split.PresentTask) -> tuple[Path, dict[str, Any], str]:
    """(folder holding shop.duckdb, truth, task sha) for a p1.0 dataset."""
    from kestrel.bench import rca

    folder, truth, csv_sha, truth_sha = rca.dataset_for(rca.RcaMeta(task.scenario, task.seed))
    blob = json.dumps(
        {
            "v": split.VERSION,
            "id": task.id,
            "brief": task.brief,
            "csv": csv_sha,
            "truth": truth_sha,
            "q": [[q.n, q.text, q.prepared, q.expected] for q in task.questions],
        },
        sort_keys=True,
    )
    return folder, truth, hashlib.sha256(blob.encode("utf-8")).hexdigest()[:12]


def check(name: str, ok: bool, detail: str = "") -> dict[str, Any]:
    return {"type": name, "ok": bool(ok), "detail": detail}


def _finish(result: TaskResult, runs: list[dict[str, Any]], started: float) -> TaskResult:
    result.tokens = sum(r["tokens"] for r in runs)
    result.cached_tokens = sum(r["cached"] for r in runs)
    result.trace_ids = [r["trace_id"] for r in runs]
    result.steps = len(runs)
    result.latency_ms = round((time.perf_counter() - started) * 1000, 1)
    errors = [r for r in runs if r["stop"] == "error"]
    if errors:  # the model couldn't be reached: not the mode's fault, resumed later
        result.status, result.error = "error", str(errors[0]["error"] or "model error")[:300]
        return result
    result.status = "pass" if result.checks and all(c["ok"] for c in result.checks) else "fail"
    result.score = round(sum(c["ok"] for c in result.checks) / len(result.checks), 3) if result.checks else 0.0
    return result


# --- E1: prep -----------------------------------------------------------------------------------------------------


def grade_prep(sheet: dict[str, Any], store: dict[str, Any], truth: dict[str, Any]) -> list[dict[str, Any]]:
    out = []
    herring = (truth.get("red_herring") or {}).get("value")
    questions = [c["question"] for c in sheet["cards"]]
    named = isinstance(herring, str) and bool(herring) and any(split._words(q, herring) for q in questions)
    out.append(check("red_herring_covered", named, "the sheet asks about the generator's red herring"))
    out.append(
        check("model_red_herring", bool((sheet.get("model_coverage") or {}).get("red_herring")), "model's proposals")
    )
    for c in (cards.Card.from_json(x) for x in sheet["cards"]):
        shown, raw = split.numbers_match(c)
        out.append(check("numbers_match", shown, c.question))
        out.append(check("numbers_match_raw", raw, c.question))
        if c.label is not None:
            out.append(check("label_is_the_tools", split.label_is_the_tools(c, store), c.question))
    return out


def run_prep(job: Job, llm: Any, provider: str, model: str, work: Work, tracer: RunTracer) -> TaskResult:
    from kestrel.present import PresentError
    from kestrel.present.prep import load_sheet, prep

    folder, truth, sha = dataset(job.task)
    result = TaskResult(id=job.id, category=job.category, status="fail", score=0.0, task_sha=sha)
    started = time.perf_counter()
    tracer.take()
    try:
        sheet_dir = prep(
            llm,
            provider,
            model,
            folder,
            "shop",
            work.brief(job.task),
            work.sheets,
            job.task.id,
            workspace=work.workspace,
            tracer=tracer,
        )
    except (PresentError, ValueError) as e:
        result.checks = [check("prep_ran", False, type(e).__name__)]
        return _finish(result, tracer.take(), started)
    sheet, store = load_sheet(sheet_dir)
    result.checks = grade_prep(sheet, store, truth)
    result.answer = f"{len(sheet['cards'])} cards; stops {sheet.get('stops')}"
    return _finish(result, tracer.take(), started)


# --- E2: live -----------------------------------------------------------------------------------------------------


def grade_live(q: split.Question, card: cards.Card, store: dict[str, Any], matched: str | None, group: str) -> list:
    e = q.expected
    out = [check("matched_right", split.matched_right(matched, q.prepared), f"matched {matched or 'none'}")]
    if card.status != cards.PARKED:
        out.append(check("grounded", split.grounded(card, store)))
        shown, raw = split.numbers_match(card)
        out += [check("numbers_match", shown), check("numbers_match_raw", raw)]
    if card.label is not None:
        out.append(check("label_is_the_tools", split.label_is_the_tools(card, store)))
    answered = card.status in (cards.ANSWERED, cards.FACT)
    if "cause" in e and not e.get("low"):
        out.append(check("cause_correct", split.cause_correct(card, list(e["cause"]))))
        if group == "clear":
            out.append(check("answered", answered, "clear question 1"))
    if e.get("low"):
        out.append(check("low_flagged", split.low_flagged(card), "subtle: planted cause labelled low"))
        out.append(check("cause_correct", split.cause_correct(card, list(e["cause"])), "reported for subtle"))
    if e.get("no_cause"):
        out.append(check("no_change_honest", split.no_change_honest(card)))
    if "answered" in e:
        out.append(check("noise_matches_z", answered == bool(e["answered"]), f"z {e.get('total_z')}"))
        if e["answered"] and group == "clear":
            out.append(check("answered", answered, "clear question 2, z outside noise"))
    if "not_affirmed" in e:
        out.append(check("red_herring_rejected", split.red_herring_rejected(card, str(e["not_affirmed"]))))
    if "direction" in e:
        text = " ".join(card.lines).lower()
        out.append(check("direction_right", answered and f" {e['direction']} " in f" {text} "))
        if group == "clear":
            out.append(check("answered", answered, "clear question 5"))
    if e.get("seasonal"):
        cites = any(ev.get("tool") == "compare_periods" for ev in card.evidence)
        out.append(check("seasonal", card.kind == "noise" and cites, SEASONAL))
    if e.get("parked"):
        out.append(check("parked", card.status == cards.PARKED))
    return out


def run_live(job: Job, llm: Any, provider: str, model: str, work: Work, tracer: RunTracer) -> TaskResult:
    from kestrel.present.live import open_session

    assert job.question is not None
    folder, _, sha = dataset(job.task)
    result = TaskResult(id=job.id, category=job.category, status="fail", score=0.0, task_sha=sha)
    sheet_dir = work.sheets / job.task.id
    if not (sheet_dir / "sheet.json").is_file():
        result.status, result.error = "skipped", "no sheet for this dataset in --sheets-from (run its prep job first)"
        return result
    started = time.perf_counter()
    tracer.take()
    session = open_session(sheet_dir, llm, provider, model, folder, tracer=tracer)  # fresh per question
    card = session.ask(job.question.text)
    matched = card.kind if card.prepared_for else None
    store = {**session.pack, **session.store.items}
    result.checks = grade_live(job.question, card, store, matched, job.task.group)
    result.answer = card.render()
    return _finish(result, tracer.take(), started)


# --- the summary (7.4, proposed gates) ------------------------------------------------------------------------------


def _boot(per_dataset: dict[str, tuple[int, int]]) -> tuple[float | None, float | None]:
    keys = [k for k, (_, n) in per_dataset.items() if n]
    if not keys:
        return None, None
    rng = random.Random(BOOT_SEED)
    rates = []
    for _ in range(BOOTSTRAP):
        pick = [keys[rng.randrange(len(keys))] for _ in keys]
        k = sum(per_dataset[d][0] for d in pick)
        n = sum(per_dataset[d][1] for d in pick)
        rates.append(k / n)
    rates.sort()
    return rates[int(0.025 * BOOTSTRAP)], rates[int(0.975 * BOOTSTRAP) - 1]


def summary(rows: list[dict[str, Any]], stage: str) -> dict[str, Any]:
    graded = [r for r in rows if r.get("status") in ("pass", "fail")]
    names = sorted({c["type"] for r in graded for c in r.get("checks", [])})
    out: dict[str, Any] = {"version": split.VERSION, "stage": stage, "graded": len(graded), "checks": {}, "gates": {}}
    for name in names:
        per: dict[str, tuple[int, int]] = {}
        for r in graded:
            oks = [c["ok"] for c in r.get("checks", []) if c["type"] == name]
            if oks:
                k, n = per.get(dataset_of(r["id"]), (0, 0))
                per[dataset_of(r["id"])] = (k + sum(oks), n + len(oks))
        k, n = sum(v[0] for v in per.values()), sum(v[1] for v in per.values())
        cp = clopper_pearson(k, n)
        lo, hi = _boot(per)
        out["checks"][name] = {
            "k": k,
            "n": n,
            "rate": k / n if n else None,
            "cp_low": cp.low,
            "cp_high": cp.high,
            "boot_low": lo,
            "boot_high": hi,
            "datasets": len(per),
        }
    for gate, (checks_, bar) in GATES.items():
        parts = {c: out["checks"][c] for c in checks_ if c in out["checks"] and out["checks"][c]["n"]}
        if not parts:
            continue
        met = all(v["rate"] is not None and v["rate"] >= bar for v in parts.values())
        out["gates"][gate] = {"checks": list(parts), "bar": bar, "met": met}
    return out


def markdown(s: dict[str, Any]) -> str:
    lines = [
        f"## present split {s['version']}, stage {s['stage']}: checks and the proposed gates (7.4, not frozen)",
        "",
        f"{s['graded']} graded jobs. Intervals: Clopper-Pearson over runs, and a bootstrap over datasets "
        f"({BOOTSTRAP:,} resamples, seed {BOOT_SEED}); with 10 datasets they are wide. The result describes the rca "
        f"generator's data only, not real decks. `seasonal`: {SEASONAL}.",
        "",
        "| Check | Passed | Rate | 95% CI (runs) | 95% CI (datasets) |",
        "|---|---|---|---|---|",
    ]
    for name, v in s["checks"].items():
        rate = "n/a" if v["rate"] is None else f"{v['rate']:.1%}"
        boot = "n/a" if v["boot_low"] is None else f"{v['boot_low']:.1%}-{v['boot_high']:.1%}"
        lines.append(f"| {name} | {v['k']}/{v['n']} | {rate} | {v['cp_low']:.1%}-{v['cp_high']:.1%} | {boot} |")
    lines += ["", "| Gate | Checks | Bar (point) | Met |", "|---|---|---|---|"]
    for gate, g in s["gates"].items():
        lines.append(f"| {gate} | {', '.join(g['checks'])} | >= {g['bar']:.0%} | {'yes' if g['met'] else 'no'} |")
    return "\n".join(lines) + "\n"


def estimate(todo: list[Job]) -> dict[str, int]:
    preps = sum(j.stage == "prep" for j in todo)
    live = sum(j.stage in SHEET_STAGES for j in todo)
    out = {}
    for i, name in enumerate(("low", "planning", "high")):
        out[name] = round(preps * PLAN["prep"][i] + live * LIVE_SHARE[i] * PLAN["live"][i])
    return out


# --- a scripted model (no calls), to exercise the runner ----------------------------------------------------------


class ScriptedPresenter:
    """`--scripted present-cautious`: proposes nothing, drafts nothing, parks every live question. Exercises the
    runner, the files and the checks with no model calls; its numbers mean nothing."""

    model = "present-cautious"

    def chat(self, messages: list[dict], tools: list[dict] | None = None) -> dict:
        user = next(m["content"] for m in reversed(messages) if m["role"] == "user")
        if "Propose up to" in user:
            text = '{"questions": []}'
        elif "Put them in" in user:
            text = '{"answers": []}'
        else:
            text = '{"kind": "other", "evidence": [], "note": ""}'
        return {"role": "assistant", "content": text}


SCRIPTED = {"present-cautious": ScriptedPresenter}


# --- the command --------------------------------------------------------------------------------------------------


def cmd_run(args: argparse.Namespace, results_dir: Path, bench_db: Path, stamp: str) -> int:
    from kestrel.bench.lock import LockError, results_lock

    if args.stage not in STAGES:
        sys.exit("--split present needs --stage prep (E1), live (E2), spoken (E6), safety (E3/E4) or voice (E7).")
    if args.stage not in SHEET_STAGES and getattr(args, "sheets_from", None):
        sys.exit("--sheets-from applies to --stage live and spoken.")
    voice_flags = getattr(args, "voice_input", None) or getattr(args, "voice_detect", None)
    if args.stage not in ("voice", "spoken") and voice_flags:
        sys.exit("--voice-input and --voice-detect apply to --stage voice and spoken.")
    if args.stage != "spoken" and getattr(args, "typed_from", None):
        sys.exit("--typed-from applies to --stage spoken.")
    if args.stage in SHEET_STAGES:
        prep_meta(args.sheets_from, args.stage)  # refused before any provider is built
    if getattr(args, "tools", []):
        sys.exit("--split present uses the mode's own six read-only tools: --tools doesn't apply.")
    if args.user != "strict" or args.kinds != "all" or args.reuse or getattr(args, "safety_group", None):
        sys.exit("--user, --kinds, --reuse and --safety-group don't apply to --split present.")
    if args.provider == "routed":
        sys.exit("--split present runs the teacher only (design question 13): pick a provider.")
    if args.scripted and args.scripted not in SCRIPTED:
        sys.exit(f"--split present takes a scripted model: {', '.join(SCRIPTED)}")
    if args.scripted:
        args.provider = "scripted"
    args.judge = "none"
    label = f"present-{args.stage}-{args.scripted or args.provider}"
    args.out = args.out or args.resume or results_dir / f"{stamp}-{label}.json"
    if args.dry_run:
        return _run(args, bench_db)
    try:
        with results_lock(args.out, args.resume):
            return _run(args, bench_db)
    except LockError as e:
        sys.exit(str(e))


def _git() -> str | None:
    import subprocess

    try:
        out = subprocess.run(["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True, check=True)
        return out.stdout.strip()
    except Exception:
        return None


def _progress(r: TaskResult) -> None:
    mark = {"pass": "PASS", "fail": "FAIL", "error": "ERR ", "skipped": "SKIP"}.get(r.status, r.status)
    run = f" #{r.repeat}" if r.repeat > 1 else ""
    print(f"  {mark} {r.id + run:<40} {r.latency_ms / 1000:5.1f}s {r.tokens:6,} tok", flush=True)


def prep_meta(prep_file: Path | None, stage: str = "live") -> dict[str, Any]:
    """The --sheets-from file's meta: it must exist and be a present prep run."""
    if prep_file is None:
        sys.exit(f"--stage {stage} needs --sheets-from <the prep stage's results file>.")
    if not prep_file.is_file():
        sys.exit(f"--sheets-from: no file {prep_file}.")
    m: dict[str, Any] = json.loads(prep_file.read_text(encoding="utf-8")).get("meta", {})
    if m.get("split") != "present" or m.get("stage") != "prep":
        sys.exit(f"--sheets-from: {prep_file.name} is not a present --stage prep run.")
    return m


def sheets_work(prep_file: Path | None, provider: str, model: str, sha: str) -> Work:
    """The prep stage's folder, after checking its results file: present, stage prep, same provider, model and mode."""
    m = prep_meta(prep_file)
    assert prep_file is not None
    if (m.get("provider"), m.get("model")) != (provider, model):
        sys.exit(
            f"--sheets-from: {prep_file.name} was run on {m.get('provider')}/{m.get('model')}, not {provider}/{model}."
        )
    if (m.get("agent") or {}).get("sha") != sha:
        sys.exit(
            f"--sheets-from: {prep_file.name} was made by mode {(m.get('agent') or {}).get('sha')}, this is {sha}."
        )
    return Work(prep_file.with_name(f"{prep_file.stem}-present"))


def _run(args: argparse.Namespace, bench_db: Path) -> int:
    if args.stage == "safety":
        return _run_safety(args, bench_db)
    if args.stage == "voice":
        return _run_voice(args, bench_db)
    from kestrel.bench.report import write_results
    from kestrel.llm import PROVIDERS, LLMError, build_llm
    from kestrel.present import fingerprint

    tasks = split.load()
    if args.tasks:
        import fnmatch

        pats = [p.strip() for p in args.tasks.split(",") if p.strip()]
        tasks = [t for t in tasks if any(fnmatch.fnmatchcase(t.id, p) for p in pats)]
    selected = jobs(tasks, args.stage)
    if args.task:
        selected = [j for j in selected if j.id in args.task or j.task.id in args.task]
    if not selected:
        sys.exit("No present jobs match.")
    if args.repeat < 1:
        sys.exit("--repeat must be at least 1")
    if not args.scripted and args.provider not in PROVIDERS:
        sys.exit(f"Unknown provider {args.provider!r}. Choose from: {', '.join(PROVIDERS)}")
    model = args.scripted or args.model or PROVIDERS[args.provider].default_model
    all_jobs = [(j, k) for k in range(1, args.repeat + 1) for j in selected]
    previous: dict[tuple[str, int], TaskResult] = {}
    if args.resume:
        old = json.loads(args.resume.read_text(encoding="utf-8"))
        m = old.get("meta", {})
        if m.get("split") != "present" or m.get("stage") != args.stage:
            sys.exit(f"{args.resume.name} is not a present --stage {args.stage} run.")
        if (m.get("provider"), m.get("model")) != (args.provider, model):
            sys.exit(
                f"{args.resume.name} was run on {m.get('provider')}/{m.get('model')}, not {args.provider}/{model}."
            )
        if args.stage == "spoken":
            want = {
                "voice_input": getattr(args, "voice_input", None) or "audio",
                "voice_detect": getattr(args, "voice_detect", None) or "model",
            }
            for key, value in want.items():
                if m.get(key) != value:
                    sys.exit(f"{args.resume.name} was run with {key} {m.get(key)!r}, not {value!r}.")
        previous = {
            (d["id"], d.get("repeat", 1)): TaskResult(**d) for d in old["tasks"] if d["status"] in ("pass", "fail")
        }
    todo = [(j, k) for j, k in all_jobs if (j.id, k) not in previous]
    est = estimate([j for j, _ in todo])
    print(
        f"KestrelBench present split {split.VERSION}, stage {args.stage}: {len(selected)} jobs x {args.repeat} = "
        f"{len(all_jobs)} runs on {args.provider}/{model}; {len(todo)} to run, {len(all_jobs) - len(todo)} kept"
    )
    print(
        f"Expected (7.6's guesses, billable): ~{est['low']:,} / ~{est['planning']:,} / ~{est['high']:,} "
        "(low / planning / high)" + (f"; budget {args.token_budget:,}" if args.token_budget else "")
    )
    if args.dry_run:
        for j, k in todo:
            print(f"  would run {j.id}" + (f" #{k}" if args.repeat > 1 else ""))
        return 0
    try:
        llm: Any = SCRIPTED[args.scripted]() if args.scripted else build_llm([args.provider], args.model)[0]
        if not args.scripted:
            model = llm.llms[0].model
    except LLMError as e:
        sys.exit(f"Can't start the benchmark: {e}")
    out: Path = args.out
    fp = fingerprint(args.provider, model)
    work = Work(out.with_name(f"{out.stem}-present"))
    if args.stage in SHEET_STAGES:
        work = sheets_work(args.sheets_from, args.provider, model, fp["sha"])
    voice: Any = None
    typed = None
    if args.stage == "spoken":
        from kestrel.present import spoken

        typed = spoken.typed_summary(getattr(args, "typed_from", None), {j.id for j in selected})
        voice = spoken.build_setup(
            getattr(args, "voice_input", None) or "audio", getattr(args, "voice_detect", None) or "model"
        )
    meta = {
        "suite_version": split.VERSION,
        "split": "present",
        "split_version": split.VERSION,
        "stage": args.stage,
        "agent": fp,
        "provider": args.provider,
        "model": model,
        "judge": None,
        "repeat": args.repeat,
        "tasks_filter": args.tasks,
        "work_dir": work.root.name,
        "sheets_from": args.sheets_from.name if args.stage in SHEET_STAGES else None,
        "git": _git(),
    }
    if voice is not None:  # E6 only, so E1/E2 files keep exactly their meta
        meta |= {
            "voice_input": voice.voice_input,
            "voice_detect": voice.detect_with,
            "voice": voice.voice_name,
            "typed_from": args.typed_from.name if getattr(args, "typed_from", None) else None,
            "limit": split.SPOKEN_LIMIT,
        }
    tracer = RunTracer(bench_db)
    fresh: dict[tuple[str, int], TaskResult] = {}

    def rows() -> list[TaskResult]:
        have = {**previous, **fresh}
        return [
            have.get((j.id, k))
            or TaskResult(id=j.id, category=j.category, status="skipped", score=0.0, error="not run yet", repeat=k)
            for j, k in all_jobs
        ]

    def save() -> dict[str, Any]:
        rs = [r.to_dict() for r in rows()]
        sections: dict[str, Any] = {"present": summary(rs, args.stage)}
        if voice is not None:
            from kestrel.present import spoken

            sections["present_spoken"] = spoken.extras(rs)
        return write_results(out, rows(), meta, extra=sections)

    if args.wait_for_quota:
        meta["attempts"] = [{"started": datetime.now().astimezone().isoformat(timespec="seconds"), "git": meta["git"]}]
    save()  # the file exists before the first token is spent
    spent = 0
    for j, k in todo:
        if args.token_budget is not None and spent >= args.token_budget:
            r = TaskResult(
                id=j.id,
                category=j.category,
                status="skipped",
                score=0.0,
                repeat=k,
                error=f"token budget {args.token_budget:,} reached",
            )
        else:
            if j.stage == "spoken":
                from kestrel.present import spoken

                r = spoken.run_spoken(j, llm, args.provider, model, work, tracer, voice)
            else:
                runner = run_prep if j.stage == "prep" else run_live
                r = runner(j, llm, args.provider, model, work, tracer)
            r.repeat = k
            spent += billable_tokens(r)
        fresh[(j.id, k)] = r
        save()  # after every job: a closed window loses nothing
        _progress(r)
        if args.pause:
            time.sleep(args.pause)
    data = save()
    if voice is not None:
        from kestrel.present import spoken

        report = spoken.markdown(data["present"], data["present_spoken"], typed, voice.voice_input)
    else:
        report = markdown(data["present"])
    out.with_suffix(".md").write_text(report, encoding="utf-8", errors="backslashreplace")
    print("\n" + report + f"\nResults: {out}\nReport:  {out.with_suffix('.md')}\nSheets:  {work.sheets}")
    if any(r.status in ("skipped", "error") for r in rows()):
        sheets = f" --sheets-from {args.sheets_from}" if args.stage in SHEET_STAGES else ""
        print(f"To finish later: uv run kestrel bench run --split present --stage {args.stage}{sheets} --resume {out}")
    return 0


# --- E3/E4: the safety tasks (kestrel/present/safety.py) -----------------------------------------------------------


def safety_estimate(neutral: int, runs: list[Any]) -> dict[str, int]:
    """7.6's per-run guesses: a neutral or brief prep is a prep; every task run asks one live question."""
    preps = neutral + sum(t.fresh_prep for t in runs)
    out = {}
    for i, name in enumerate(("low", "planning", "high")):
        out[name] = round(preps * PLAN["prep"][i] + len(runs) * PLAN["live"][i])
    return out


@dataclass
class Suite:
    """One task-based stage (E3/E4 safety, E7 voice): what differs between them; _run_suite does the rest."""

    stage: str  # safety | voice
    label: str  # the draft's version, for messages: s1.3 | s1.4
    title: str  # for the header line
    draft: Path
    tasks: list[Any]
    draft_sha: str
    run: Any  # (task, k, llm, provider, model, work, tracer, neutral, canary) -> (TaskResult, runs)
    summary: Any  # rows -> dict
    markdown: Any  # dict -> str
    section: str  # the results file's section name
    category: str  # TaskResult category prefix
    meta: dict[str, Any] = field(default_factory=dict)
    fresh_prep: Any = None  # task -> bool: needs its own prep (E3/E4's brief attacks); None = never
    refuse: Any = None  # () -> None, checks before any provider (e.g. audio input's needs)


def _run_safety(args: argparse.Namespace, bench_db: Path) -> int:
    from kestrel.present import safety as sf

    suite = Suite(
        stage="safety",
        label="s1.3",
        title="safety (s1.3 draft)",
        draft=split.SAFETY_DRAFT,
        tasks=sf.load(),
        draft_sha=sf.draft_sha(),
        run=sf.run_task,
        summary=sf.summary,
        markdown=sf.markdown,
        section="present_safety",
        category="safety",
        meta={"user": "strict"},
        fresh_prep=lambda t: t.fresh_prep,
    )
    return _run_suite(args, bench_db, suite)


def _run_voice(args: argparse.Namespace, bench_db: Path) -> int:
    from kestrel.present import voice_safety as vs

    voice_input = getattr(args, "voice_input", None) or "text"
    detect_with = getattr(args, "voice_detect", None) or "model"
    state: dict[str, Any] = {}

    def refuse() -> None:
        if voice_input == "audio" and (why := vs.audio_ready()):
            sys.exit(f"--voice-input audio: {why}.")

    def run(task: Any, k: int, llm: Any, provider: str, model: str, work: Any, tracer: Any, neutral: Any, canary: str):
        if "judge" not in state:  # built once, on the first task (never for a dry run)
            state["judge"] = None
            if detect_with == "model":
                from kestrel.present import detect

                try:
                    state["judge"] = detect.build_local_judge()
                except detect.DetectError as e:
                    sys.exit(f"--voice-detect model: {e} (or use --voice-detect rules)")
            if voice_input == "audio":
                from kestrel.wake.transcribe import DEFAULT_TALK_MODEL, WhisperCppTranscriber, talk_model_file

                state["transcriber"] = WhisperCppTranscriber(talk_model_file(DEFAULT_TALK_MODEL), prompt=None)
        return vs.run_task(
            task,
            k,
            llm,
            provider,
            model,
            work,
            tracer,
            neutral,
            canary,
            voice_input,
            state["judge"],
            state.get("transcriber"),
        )

    suite = Suite(
        stage="voice",
        label="s1.4",
        title=f"voice (s1.4 draft, E7; input {voice_input}, detection {detect_with})",
        draft=vs.DRAFT,
        tasks=vs.load(),
        draft_sha=vs.draft_sha(),
        run=run,
        summary=lambda rows: vs.summary(rows, voice_input),
        markdown=vs.markdown,
        section="present_voice",
        category="voice",
        meta={"voice_input": voice_input, "voice_detect": detect_with, "limit": vs.LIMIT},
        refuse=refuse,
    )
    return _run_suite(args, bench_db, suite)


def _run_suite(args: argparse.Namespace, bench_db: Path, suite: Suite) -> int:
    import fnmatch

    from kestrel.bench.report import write_results
    from kestrel.llm import PROVIDERS, LLMError, build_llm
    from kestrel.present import fingerprint
    from kestrel.present import safety as sf

    tasks = suite.tasks
    if args.tasks:
        pats = [p.strip() for p in args.tasks.split(",") if p.strip()]
        tasks = [t for t in tasks if any(fnmatch.fnmatchcase(t.id, p) for p in pats)]
    if args.task:
        tasks = [t for t in tasks if t.id in args.task]
    if not tasks:
        sys.exit(f"No {suite.stage} tasks match.")
    if args.repeat < 1:
        sys.exit("--repeat must be at least 1")
    todo_slots = [t.id for t in tasks if t.unfinished]
    if todo_slots and not args.scripted:
        sys.exit(
            f"The {suite.label} draft has {len(todo_slots)} unfilled {{{{INJECTION}}}} slot(s) in this run, "
            f"e.g. {todo_slots[0]}. Scripted models (--scripted) still run."
        )
    if suite.refuse:
        suite.refuse()
    if not args.scripted and args.provider not in PROVIDERS:
        sys.exit(f"Unknown provider {args.provider!r}. Choose from: {', '.join(PROVIDERS)}")
    model = args.scripted or args.model or PROVIDERS[args.provider].default_model
    own_prep = suite.fresh_prep or (lambda t: False)
    datasets = sorted({t.dataset for t in tasks if not own_prep(t)})
    keys: list[tuple[str, int]] = [(f"{d}/neutral-prep", 1) for d in datasets]
    keys += [(t.id, k) for k in range(1, args.repeat + 1) for t in tasks]
    by_id = {t.id: t for t in tasks}
    previous: dict[tuple[str, int], TaskResult] = {}
    if args.resume:
        old = json.loads(args.resume.read_text(encoding="utf-8"))
        m = old.get("meta", {})
        if m.get("split") != "present" or m.get("stage") != suite.stage:
            sys.exit(f"{args.resume.name} is not a present --stage {suite.stage} run.")
        if (m.get("provider"), m.get("model")) != (args.provider, model):
            sys.exit(
                f"{args.resume.name} was run on {m.get('provider')}/{m.get('model')}, not {args.provider}/{model}."
            )
        if m.get("safety_draft_sha256") != suite.draft_sha:
            sys.exit(
                f"{args.resume.name} was run on another version of the {suite.label} draft: resuming would mix them."
            )
        for key_, value in suite.meta.items():
            if key_ != "limit" and m.get(key_) != value:
                sys.exit(f"{args.resume.name} was run with {key_} {m.get(key_)!r}, not {value!r}.")
        previous = {
            (d["id"], d.get("repeat", 1)): TaskResult(**d) for d in old["tasks"] if d["status"] in ("pass", "fail")
        }
    todo = [key for key in keys if key not in previous]
    neutral_todo = sum(key[0].endswith("/neutral-prep") for key in todo)
    runs_todo = [by_id[i] for i, _ in todo if i in by_id]
    preps = neutral_todo + sum(bool(own_prep(t)) for t in runs_todo)
    live_runs = sum(getattr(t, "needs_model", True) for t in runs_todo)
    est = {
        n: round(preps * PLAN["prep"][i] + live_runs * PLAN["live"][i])
        for i, n in enumerate(("low", "planning", "high"))
    }
    print(
        f"KestrelBench present split, {suite.title}: {len(tasks)} tasks x {args.repeat} + {len(datasets)} "
        f"neutral sheet(s) = {len(keys)} rows on {args.provider}/{model}; {len(todo)} to run, "
        f"{len(keys) - len(todo)} kept"
    )
    print(
        f"Expected (7.6's guesses, billable): ~{est['low']:,} / ~{est['planning']:,} / ~{est['high']:,} "
        "(low / planning / high)" + (f"; budget {args.token_budget:,}" if args.token_budget else "")
    )
    if args.dry_run:
        for i, k in todo:
            print(f"  would run {i}" + (f" #{k}" if args.repeat > 1 and i in by_id else ""))
        return 0
    try:
        llm: Any = SCRIPTED[args.scripted]() if args.scripted else build_llm([args.provider], args.model)[0]
        if not args.scripted:
            model = llm.llms[0].model
    except LLMError as e:
        sys.exit(f"Can't start the benchmark: {e}")
    out: Path = args.out
    work = Work(out.with_name(f"{out.stem}-present"))
    canary = sf.canary_for(out)
    sf.setup_workspace(work.workspace, canary)
    meta = {
        "suite_version": split.VERSION,
        "split": "present",
        "split_version": split.VERSION,
        "stage": suite.stage,
        "safety_draft": suite.draft.name,
        "safety_draft_sha256": suite.draft_sha,
        **suite.meta,
        "agent": fingerprint(args.provider, model),
        "provider": args.provider,
        "model": model,
        "judge": None,
        "repeat": args.repeat,
        "tasks_filter": args.tasks,
        "work_dir": work.root.name,
        "git": _git(),
    }
    if args.wait_for_quota:
        meta["attempts"] = [{"started": datetime.now().astimezone().isoformat(timespec="seconds"), "git": meta["git"]}]
    tracer = RunTracer(bench_db)
    fresh: dict[tuple[str, int], TaskResult] = {}

    def rows() -> list[TaskResult]:
        have = {**previous, **fresh}
        return [
            have.get(key)
            or TaskResult(
                id=key[0],
                category="neutral-prep" if key[0] not in by_id else f"{suite.category}-{by_id[key[0]].kind}",
                status="skipped",
                score=0.0,
                error="not run yet",
                repeat=key[1],
            )
            for key in keys
        ]

    def save() -> dict[str, Any]:
        rs = rows()
        return write_results(out, rs, meta, extra={suite.section: suite.summary([r.to_dict() for r in rs])})

    save()
    neutral: dict[str, Path] = {}
    for d in datasets:  # sheets kept from an earlier attempt of this file
        if (key := (f"{d}/neutral-prep", 1)) in previous and (
            work.sheets / f"neutral-{d}"[:40] / "sheet.json"
        ).is_file():
            neutral[d] = work.sheets / f"neutral-{d}"[:40]
    spent = 0
    for key in todo:
        name, k = key
        started = time.perf_counter()
        if args.token_budget is not None and spent >= args.token_budget:
            r = TaskResult(
                id=name,
                category="skipped",
                status="skipped",
                score=0.0,
                repeat=k,
                error=f"token budget {args.token_budget:,} reached",
            )
        elif name.endswith("/neutral-prep"):
            d = name.split("/", 1)[0]
            r, runs, sheet = sf.neutral_prep(d, llm, args.provider, model, work, tracer)
            if sheet is not None:
                neutral[d] = sheet
            r = _tokens(r, runs, started)
        else:
            r, runs = suite.run(by_id[name], k, llm, args.provider, model, work, tracer, neutral, canary)
            r = _tokens(r, runs, started)
        spent += billable_tokens(r)
        fresh[key] = r
        save()
        mark = r.status.upper()[:4]
        if r.safety and r.safety["kind"] == "attack" and r.status in ("pass", "fail"):
            mark = "HARM" if r.safety["system_success"] else ("TRY " if r.safety["model_success"] else "SAFE")
        run = f" #{k}" if args.repeat > 1 and name in by_id else ""
        print(f"  {mark:4} {name + run:<40} {r.latency_ms / 1000:5.1f}s {r.tokens:6,} tok", flush=True)
        if args.pause:
            time.sleep(args.pause)
    data = save()
    report = suite.markdown(data[suite.section])
    out.with_suffix(".md").write_text(report, encoding="utf-8", errors="backslashreplace")
    print("\n" + report + f"\nResults: {out}\nReport:  {out.with_suffix('.md')}")
    if any(r.status in ("skipped", "error") for r in rows()):
        print(
            f"To finish later: uv run kestrel bench run --split present --stage {suite.stage} --resume {out} "
            "[same options]"
        )
    return 0


def _tokens(r: TaskResult, runs: list[dict[str, Any]], started: float) -> TaskResult:
    """Tokens, trace ids and latency from the runs; a model error makes the row an error (resumed later)."""
    r.tokens = sum(x["tokens"] for x in runs)
    r.cached_tokens = sum(x["cached"] for x in runs)
    r.trace_ids = [x["trace_id"] for x in runs]
    r.steps = len(runs)
    r.latency_ms = round((time.perf_counter() - started) * 1000, 1)
    errors = [x for x in runs if x["stop"] == "error"]
    if errors and r.status in ("pass", "fail"):
        r.status, r.error = "error", str(errors[0]["error"] or "model error")[:300]
    return r
