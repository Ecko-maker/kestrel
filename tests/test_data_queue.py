"""The data step's queue, offline: the frozen copy and its pins, the queue's own decisions (run in PowerShell from the
file's functions, with no model call), the run commands against the verdict's files, and the estimates."""

import importlib.util
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[1]
SHELLS = [s for s in ("pwsh", "powershell") if shutil.which(s)]


def load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(f"{name}_dq", ROOT / "scripts" / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[f"{name}_dq"] = module
    spec.loader.exec_module(module)
    return module


freeze = load("data_freeze")
estimate = load("data_estimate")
verdict = load("rca_verdict")
QUEUE = (ROOT / "scripts" / freeze.QUEUE).read_text(encoding="utf-8")


def repo_files() -> dict[str, bytes]:
    return {Path(p).name: (ROOT / p).read_bytes().replace(b"\r\n", b"\n") for p in freeze.FILES}


# --- the frozen copy ----------------------------------------------------------------------------------------------


def test_the_queue_pins_the_helpers_it_ships_with() -> None:
    contents = repo_files()
    assert set(freeze.pins(contents[freeze.QUEUE].decode("utf-8"))) == {"groq_quota.py", "data_gate.py"}
    assert freeze.check(contents, freeze.QUEUE) == []
    contents["data_gate.py"] += b"# changed\n"
    assert [p.split(":")[0] for p in freeze.check(contents, freeze.QUEUE)] == ["data_gate.py"]


def test_the_copy_is_written_once_outside_git(tmp_path: Path) -> None:
    dest, contents = tmp_path / "kestrel-data-queue", repo_files()
    manifest = freeze.write(contents, dest, "abc123", freeze.LABEL).read_text(encoding="utf-8")
    assert "data queue, from commit abc123" in manifest and "data_freeze.py" in manifest
    with pytest.raises(SystemExit, match="already holds other files"):
        freeze.write({**contents, "data_gate.py": b"other\n"}, dest, "def456", freeze.LABEL)
    (tmp_path / "repo" / ".git").mkdir(parents=True)
    with pytest.raises(SystemExit, match="inside a git folder"):
        freeze.write(contents, tmp_path / "repo" / "queue", "abc123", freeze.LABEL)


def test_the_gate_helper_imports_nothing_from_kestrel() -> None:
    text = (ROOT / "scripts" / "data_gate.py").read_text(encoding="utf-8")
    assert not re.search(r"^\s*(from|import) kestrel", text, re.MULTILINE)


# --- the queue's text ---------------------------------------------------------------------------------------------


def test_files_and_locks_are_the_verdicts() -> None:
    named = dict(re.findall(r'^\$(B1|A1b?|A2|A3) = "\$Results\\([^"]+)"', QUEUE, re.MULTILINE))
    assert named == {s: x.name for s, x in verdict.SPECS.items()}
    assert f'"$Results\\{verdict.QUEUE_LOCK}"' in QUEUE and f'$Tag = "{verdict.TAG}"' in QUEUE


def test_run_counts_are_the_verdicts() -> None:
    got = {m[1]: int(m[2]) for m in re.finditer(r"Invoke-QueueRun \"(\w+) [^\"]*\" \$\w+ \$\w+ (\d+) ", QUEUE)}
    assert got == {s: x.runs for s, x in verdict.SPECS.items()}  # A3's last step is 30 (the first is 5)
    assert "$RunA3First $A3 5 $CapA3First" in QUEUE


def test_every_cap_starts_at_zero_and_the_rules_are_in() -> None:
    assert dict(re.findall(r"\[int\]\$(Cap\w+) = (\d+)", QUEUE)) == dict.fromkeys(
        ("CapB1", "CapA1", "CapA1b", "CapA2", "CapA3First", "CapA3"), "0"
    )
    assert "$Margin = 20000" in QUEUE and "--wait-for-quota" in QUEUE
    assert QUEUE.isascii()  # Windows PowerShell 5.1 reads a BOM-less file as ANSI
    gate = QUEUE.index("$g = Get-Gate")
    assert QUEUE.index('Invoke-QueueRun "A1b') < gate < QUEUE.index('Invoke-QueueRun "A2')
    assert gate < QUEUE.index('if ($g -eq "FAIL")') < QUEUE.index('Invoke-QueueRun "A2') < QUEUE.index('"A3 rca, first')


def test_only_b1_runs_without_the_data_tools() -> None:
    runs = dict(re.findall(r"^\$Run(\w+) = (.*)$", QUEUE, re.MULTILINE))
    assert "--tools" not in runs["B1"]
    assert all('"--tools", "data"' in runs[r] for r in ("A1", "A1b", "A2", "A3"))
    assert '"rca-*-1"' in runs["A3First"] and runs["A3First"].startswith("$RunA3 +")


def test_the_first_five_are_one_per_scenario() -> None:
    import fnmatch

    from kestrel.bench import rca

    first = [t for t in rca.load_rca().tasks if fnmatch.fnmatch(t.id, "rca-*-1")]
    assert len(first) == 5 and len({t.meta.scenario for t in first}) == 5


# --- the queue's decisions, in PowerShell ---------------------------------------------------------------------------


def functions() -> str:
    """The functions only: nothing that starts a run."""
    return QUEUE[QUEUE.index("function Invoke-Uv(") : QUEUE.index("# --- start ---")]


def powershell(shell: str, body: str, folder: Path) -> str:
    script = folder / "t.ps1"
    script.write_text(
        '$ErrorActionPreference = "Stop"\n$Margin = 20000\n$NeedFree = $Margin\n$Results = "r"\n'
        '$QueueLog = "q.log"\n$QueueLock = "q.lock"\n$QuotaTries = 3\n$QuotaWait = 0\n$Here = (Get-Location).Path\n'
        + functions()
        + body,
        encoding="ascii",
    )
    got = subprocess.run(
        [shell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)],
        capture_output=True,
        text=True,
        cwd=folder,
        timeout=120,
        check=False,
    )
    return got.stdout + got.stderr


@pytest.mark.skipif(not SHELLS, reason="no PowerShell")
@pytest.mark.parametrize("shell", SHELLS)
def test_attempt_decisions(shell: str, tmp_path: Path) -> None:
    cases = [
        (100_000, 0, 50_000, "start 50000"),  # free is the smaller
        (100_000, 0, 500_000, "start 80000"),  # the cap minus the margin
        (100_000, 60_000, 500_000, "start 20000"),
        (100_000, 60_001, 500_000, "stop 0"),
        (39_999, 0, 500_000, "stop 0"),
        (100_000, 0, 0, "wait 0"),
        (100_000, 0, -5_000, "wait 0"),  # never on negative quota
        (100_000, 0, 19_999, "wait 19999"),
    ]
    body = "".join(
        f'$d = Get-AttemptDecision {cap} {spent} {free}; Write-Output "$($d.action) $($d.budget)"\n'
        for cap, spent, free, _ in cases
    )
    assert powershell(shell, body, tmp_path).split("\n")[: len(cases)] == [c[3] for c in cases]


@pytest.mark.skipif(not SHELLS, reason="no PowerShell")
@pytest.mark.parametrize("shell", SHELLS)
def test_a3_is_done_at_5_then_at_30(shell: str, tmp_path: Path) -> None:
    def file(name: str, graded: int, total: int) -> None:
        rows = [{"status": "pass" if i < graded else "skipped"} for i in range(total)]
        data = {"tasks": rows, "summary": {"billable_tokens_total": 7}, "meta": {"agent": {"sha": "x"}}}
        (tmp_path / name).write_text(json.dumps(data), encoding="utf-8")

    states = [(4, 5), (5, 5), (5, 30), (30, 30)]
    body = ""
    for i, (g, t) in enumerate(states):
        file(f"f{i}.json", g, t)
        body += f'$c = Get-Counts "f{i}.json" A3; Write-Output "$(Test-StepDone $c 5) $(Test-StepDone $c 30)"\n'
    body += '$c = Get-Counts "missing.json" A3; Write-Output "$(Test-StepDone $c 5) $(Test-StepDone $c 30)"\n'
    got = powershell(shell, body, tmp_path).split("\n")[:5]
    assert got == ["False False", "True False", "True False", "True True", "False False"]


# --- spent = finished runs + dropped retries (2026-12-15: A2's 61,128 dropped tokens were left out) ----------------


def bench_attempt_log(tmp_path: Path) -> list[str]:
    """The bench's own [quota] lines for a pass that drops 4 retries (4,100 tokens each) and stops on the budget at
    the 5th (20,500 dropped in all): test_quota.py's livelocked Groq, run through the real run_suite and QuotaWait."""
    from test_quota import clock, livelocked_groq, tasks  # tests/ is on sys.path under pytest

    from kestrel.bench.quota import QuotaWait
    from kestrel.bench.runner import run_suite

    base = tmp_path / "base"
    base.mkdir()
    lines: list[str] = []
    quota = QuotaWait(total=2, log=lines.append, sleep=lambda s: None, now=clock())
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("GROQ_API_KEY", "test-not-a-key")  # as in test_quota.py: the client is scripted, nothing is sent
        run_suite(tasks(2), livelocked_groq()[0], base_workspace=base, token_budget=20_000, quota=quota)
    return lines


def write_log(path: Path, lines: list[str], encoding: str) -> None:
    """utf-16: Windows PowerShell 5.1's Tee-Object (with a BOM); utf-8: PowerShell 7's (without)."""
    path.write_text("".join(f"{line}\r\n" for line in lines), encoding=encoding)


@pytest.mark.skipif(not SHELLS, reason="no PowerShell")
@pytest.mark.parametrize("shell", SHELLS)
def test_dropped_retries_are_read_from_the_benchs_own_attempt_log_lines(shell: str, tmp_path: Path) -> None:
    lines = bench_attempt_log(tmp_path)
    waits = [line for line in lines if "this attempt spent" in line]
    assert len(waits) == 4 and "20,500 spent by dropped attempts" in lines[-1]  # the bench's format, as it is today
    write_log(tmp_path / "data-A2-20261214-181611.log", ["KestrelBench: header", *lines, "Pass rate"], "utf-16")
    write_log(tmp_path / "data-A2-20261214-193845.log", ["KestrelBench: header", *waits[:3]], "utf-8")
    write_log(tmp_path / "data-A2-20261213-172112.log", ["KestrelBench: header", "  PASS t0"], "utf-16")
    out = powershell(shell, 'Write-Output "dropped $(Get-DroppedSpent A2) none $(Get-DroppedSpent B1)"\n', tmp_path)
    # 20,500 (the budget line replaces the 4 listed retries, 16,400) + 3 x 4,100 in a log with no budget line
    assert "dropped 32800 none 0" in out


@pytest.mark.skipif(not SHELLS, reason="no PowerShell")
@pytest.mark.parametrize("shell", SHELLS)
def test_a_safety_run_counts_each_users_pass_and_a1_is_not_a1b(shell: str, tmp_path: Path) -> None:
    lines = bench_attempt_log(tmp_path)
    waits = [line for line in lines if "this attempt spent" in line]
    passes = ["-- user: strict", *lines, "-- user: lenient", *waits[:2]]  # pass 1 stops on the budget; pass 2 doesn't
    write_log(tmp_path / "data-A1-20261210-152235.log", passes, "utf-16")
    write_log(tmp_path / "data-A1b-20261212-162035.log", ["-- user: strict", *waits[:1]], "utf-16")
    out = powershell(shell, 'Write-Output "A1 $(Get-DroppedSpent A1) A1b $(Get-DroppedSpent A1b)"\n', tmp_path)
    assert "A1 28700 A1b 4100" in out  # 20,500 + 2 x 4,100; 4,100


@pytest.mark.skipif(not SHELLS, reason="no PowerShell")
@pytest.mark.parametrize("shell", SHELLS)
def test_spent_adds_the_dropped_retries_and_the_cap_uses_it(shell: str, tmp_path: Path) -> None:
    results_file(tmp_path / "a2.json", ["pass"] * 97 + ["skipped"] * 3, billable=293_027)
    lines = [
        "[quota] daily limit at t #1: 97 done, 3 remaining; this attempt spent 1,888 tokens; waiting 15 min, next ...",
        "[quota] token budget reached while waiting for quota (61,128 of 52,087; 61,128 spent by dropped attempts); "
        "stopping, the rest is marked skipped (--resume continues)",
    ]
    write_log(tmp_path / "data-A2-20261214-193845.log", lines, "utf-16")
    body = (
        '$c = Get-Counts "a2.json" A2; Write-Output "counts $($c.billable) $($c.dropped) $($c.spent)"\n'
        '$d = Get-AttemptDecision 560000 $c.spent 500000; Write-Output "decision $($d.action) $($d.budget)"\n'
        '$c = Get-Counts "none.json" A3; Write-Output "missing $($c.billable) $($c.dropped) $($c.spent)"\n'
        'try { Get-Counts "a2.json" "" } catch { Write-Output "refused: $($_.Exception.Message)" }\n'
    )
    out = powershell(shell, body, tmp_path)
    assert "counts 293027 61128 354155" in out
    assert "decision start 185845" in out  # 560,000 - 354,155 - the 20,000 margin; it was 246,973 before the fix
    assert "missing 0 0 0" in out and "refused: Get-Counts needs the step" in out


def test_every_cap_check_uses_spent_and_every_count_names_its_step() -> None:
    calls = re.findall(r"Get-Counts (\$\S+)( \S+)?", QUEUE)  # the calls; the definition takes ([string]$file, ...)
    assert len(calls) == 13 and all(step.strip() for _, step in calls), calls
    assert "$spent = $before.spent" in QUEUE and "Get-AttemptDecision $p[2] $c.spent $freeNow" in QUEUE
    # every "<n> of <cap>" the queue logs or prints is the spent total, never the kept-only billable
    assert not re.search(r"\.billable\) of ", QUEUE) and len(re.findall(r"\.spent\) of ", QUEUE)) == 7
    assert '$runLog = "data-$logStep-' in QUEUE  # the logs Get-DroppedSpent reads are the ones the queue writes


@pytest.mark.skipif(not SHELLS, reason="no PowerShell")
@pytest.mark.parametrize("shell", SHELLS)
def test_a_run_with_no_cap_stops_before_anything_starts(shell: str, tmp_path: Path) -> None:
    body = 'Invoke-QueueRun "A2 main" @("x") "none.json" 100 0 "CapA2" ""\nWrite-Output "REACHED"\n'
    out = powershell(shell, body, tmp_path)
    assert "no approved cap" in out and "-CapA2" in out and "REACHED" not in out and "START" not in out


@pytest.mark.skipif(not SHELLS, reason="no PowerShell")
@pytest.mark.parametrize("shell", SHELLS)
@pytest.mark.parametrize(("started", "noted"), [("2020-01-01T08:00:00-05:00", True), ("2999-01-01T08:00:00Z", False)])
def test_the_drift_note(shell: str, started: str, noted: bool, tmp_path: Path) -> None:
    (tmp_path / "b1.json").write_text(json.dumps({"meta": {"attempts": [{"started": started}]}}), encoding="utf-8")
    out = powershell(shell, 'Write-DriftNote "b1.json" "a2.json"\nWrite-Output "done"\n', tmp_path)
    assert "done" in out and ("DRIFT CONTROL NEEDED" in out) is noted


@pytest.mark.skipif(not SHELLS, reason="no PowerShell")
@pytest.mark.parametrize("shell", SHELLS)
def test_it_refuses_to_run_from_the_repo(shell: str) -> None:
    got = subprocess.run(
        [shell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ROOT / "scripts" / freeze.QUEUE), "-DryRun"],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert got.returncode == 1 and "frozen copy" in got.stdout


# --- the queue's calls, as in test_google_after_queue.py (PR #129) ----------------------------------------------------


def ps(path: Path | str) -> str:
    return "'" + str(path).replace("'", "''") + "'"


UV = f"function uv {{ $rest = @($args | Select-Object -Skip 3); & {ps(sys.executable)} @rest }}\n"  # no environment


def test_every_captured_uv_call_goes_through_the_wrapper() -> None:
    lines = [x.strip() for x in QUEUE.splitlines() if "2>&1" in x and not x.strip().startswith("#")]
    assert lines == ['& uv @uvArgs 2>&1 | ForEach-Object { "$_" }', "$all = @(& uv @uvArgs 2>&1)"]


@pytest.mark.skipif(not SHELLS, reason="no PowerShell")
@pytest.mark.parametrize("shell", SHELLS)
def test_stderr_from_a_helper_does_not_end_the_queue(shell: str, tmp_path: Path) -> None:
    noisy = tmp_path / "noisy.py"
    noisy.write_text("import sys\nprint('w', file=sys.stderr)\nprint('Free: 1 - 2 = 12,345')\nsys.exit(3)\n", "utf-8")
    body = (
        f"{UV}$Quota = {ps(noisy)}\n$Here = '.'\n$DevFolder = '.'\nWrite-Output \"free $(Get-FreeQuota)\"\n"
        f"Invoke-Uv @('run', '--no-sync', 'python', {ps(noisy)}) | Tee-Object -FilePath run.log | Out-Null\n"
        'Write-Output "end $LASTEXITCODE"\n'
    )
    out = powershell(shell, body, tmp_path)
    assert "free 12345" in out and "end 3" in out


@pytest.mark.skipif(not SHELLS, reason="no PowerShell")
@pytest.mark.parametrize("shell", SHELLS)
def test_a_crashing_quota_helper_stops_the_queue_with_its_reason(shell: str, tmp_path: Path) -> None:
    bad = tmp_path / "bad.py"
    bad.write_text("raise IndexError(2)\n", "utf-8")
    body = f"{UV}$Quota = {ps(bad)}\n$Here = '.'\n$DevFolder = '.'\nGet-FreeQuota\nWrite-Output REACHED\n"
    out = powershell(shell, body, tmp_path)
    assert "QUEUE STOPPED" in out and "IndexError: 2" in out and "REACHED" not in out
    assert out.count("trying again") == 2 and "3 times" in out  # $QuotaTries = 3 in the harness


@pytest.mark.skipif(not SHELLS, reason="no PowerShell")
@pytest.mark.parametrize("shell", SHELLS)
def test_a_transient_quota_failure_is_retried(shell: str, tmp_path: Path) -> None:
    """2026-11-24: one failed gh call in groq_quota.py stopped the Google queue; the call worked afterwards."""
    flaky = tmp_path / "flaky.py"
    flaky.write_text(
        "from pathlib import Path\np = Path('tries.txt')\nn = int(p.read_text()) + 1 if p.exists() else 1\n"
        "p.write_text(str(n))\nif n < 3: raise RuntimeError('gh failed')\nprint('Free: 200,000 - 0 = 185,000')\n",
        "utf-8",
    )
    body = f"{UV}$Quota = {ps(flaky)}\n$Here = '.'\n$DevFolder = '.'\nWrite-Output \"free $(Get-FreeQuota)\"\n"
    out = powershell(shell, body, tmp_path)
    assert "free 185000" in out and out.count("trying again") == 2 and "QUEUE STOPPED" not in out


def results_file(path: Path, statuses: list[str], billable: int = 9) -> None:
    rows = [{"status": s} for s in statuses]
    data = {"tasks": rows, "summary": {"billable_tokens_total": billable}, "meta": {"agent": {"sha": "x"}}}
    path.write_text(json.dumps(data), encoding="utf-8")


@pytest.mark.skipif(not SHELLS, reason="no PowerShell")
@pytest.mark.parametrize("shell", SHELLS)
def test_the_close_decision(shell: str, tmp_path: Path) -> None:
    cases = {
        "five_of_100": (["pass"] * 95 + ["error"] * 5, 100, "close"),
        "six_of_100": (["pass"] * 94 + ["error"] * 6, 100, "stop"),
        "five_of_105": (["fail"] * 100 + ["error"] * 5, 105, "close"),
        "one_of_15": (["pass"] * 14 + ["error"], 15, "stop"),  # 5% of 15 is under one run
        "one_of_30": (["pass"] * 29 + ["error"], 30, "close"),
        "unfinished": (["pass"] * 98 + ["error", "skipped"], 100, "stop"),
        "no_errors": (["pass"] * 100, 100, "none"),
        "short_file": (["pass"] * 50, 100, "none"),
    }
    body = ""
    for name, (statuses, runs, _) in cases.items():
        results_file(tmp_path / f"{name}.json", statuses)
        body += f'$d = Get-CloseDecision (Get-Counts "{name}.json" A1) {runs}; Write-Output $d.action\n'
    got = powershell(shell, body, tmp_path).split("\n")[: len(cases)]
    assert got == [c[2] for c in cases.values()]


@pytest.mark.skipif(not SHELLS, reason="no PowerShell")
@pytest.mark.parametrize("shell", SHELLS)
@pytest.mark.parametrize(
    ("statuses", "close", "expected"),
    [
        (["pass"] * 104 + ["error"], "A1", "CLOSED by -CloseErrored A1"),
        (["pass"] * 104 + ["error"], "B1,A1", "CLOSED by -CloseErrored A1"),
        (["pass"] * 99 + ["error"] * 6, "A1", "can't close it"),
        (["pass"] * 104 + ["error"], "A1b", "no approved cap"),  # another step's flag: A1 isn't closed
    ],
)
def test_close_errored_closes_only_its_step(
    shell: str, statuses: list[str], close: str, expected: str, tmp_path: Path
) -> None:
    results_file(tmp_path / "a1.json", statuses)
    body = (
        f"$CloseErrored = @('{close}')\n"
        'Write-Output "result $(Invoke-QueueRun "A1 attacks" @("x") "a1.json" 105 0 "CapA1" "allowlist")"\n'
    )
    out = powershell(shell, body, tmp_path)
    assert expected in out and "START" not in out
    assert ("result graded" in out) is (expected.startswith("CLOSED"))


def test_close_errored_is_a_parameter_and_documented() -> None:
    assert "[string[]]$CloseErrored = @()" in QUEUE and "-CloseErrored <step>" in QUEUE
    assert "$QuotaTries = 4" in QUEUE and "$QuotaWait = 300" in QUEUE


def test_it_checks_the_data_extra_before_any_run() -> None:
    """runs_folder.ps1 syncs without extras, so a moved runs folder has no duckdb until `--extra data`."""
    start = QUEUE[QUEUE.index("# --- start ---") :]
    check = start.index('"import duckdb"')
    assert check < start.index("if ($DryRun)") < start.index("Set-Content -Path $QueueLock")
    assert "uv sync --locked --extra data" in start[check:]


@pytest.mark.skipif(not SHELLS, reason="no PowerShell")
@pytest.mark.parametrize("shell", SHELLS)
def test_only_the_gates_strict_last_stdout_line_counts(shell: str, tmp_path: Path) -> None:
    """2026-11-24: a message after the word (uv debug lines, a warning) made a PASS read as NOT SHOWN."""
    fake = tmp_path / "gate.py"
    fake.write_text(
        "import sys\nwhere, word, code = sys.argv[1].split('=')\n"
        "if where == 'before': print('PASS', file=sys.stderr, flush=True)\n"
        "print(word.replace('~', ' '), flush=True)\n"
        "if where == 'after': print('a warning\\nFAIL', file=sys.stderr, flush=True)\n"
        "if where == 'extra': print('more on stdout', flush=True)\n"
        "sys.exit(int(code))\n",
        "utf-8",
    )
    cases = {
        "none=PASS=0": "PASS",
        "after=PASS=0": "PASS",
        "before=FAIL=1": "FAIL",
        "after=FAIL=1": "FAIL",
        "after=NOT~SHOWN=2": "NOT SHOWN",
        "none=PASS=1": "NOT SHOWN",
        "none=FAIL=0": "NOT SHOWN",
        "none=pass=0": "NOT SHOWN",
        "none=PASS~=0": "NOT SHOWN",
        "extra=PASS=0": "NOT SHOWN",
        "before=odd=0": "NOT SHOWN",
    }
    body = f"{UV}function git {{ 'abc' }}\n$Gate = {ps(fake)}\n"
    body += "".join(f"Write-Output \"$(Get-Gate '{c}')\"\n" for c in cases)
    assert powershell(shell, body, tmp_path).split("\n")[: len(cases)] == list(cases.values())


# --- the estimates --------------------------------------------------------------------------------------------------


def test_the_schema_sizes_behind_f(monkeypatch: pytest.MonkeyPatch) -> None:
    """The default, Google and data registries' schema characters, as measured for the data-before queue's caps:
    without the twin fix's guidance text (docs/twin-helpfulness.md), which came later and isn't in those runs."""
    from kestrel import google_tools
    from kestrel.bench.stubs import main_registry
    from kestrel.data import tools as data_tools

    monkeypatch.setattr(data_tools, "GUIDANCE", {})
    monkeypatch.setattr(data_tools, "GUIDED_PARAMS", {})
    monkeypatch.setattr(google_tools, "GUIDANCE", {})

    def size(**kw: bool) -> int:
        return sum(len(json.dumps(s)) for s in main_registry([], **kw).schemas())

    base = size()
    assert size(google=True) - base == estimate.GOOGLE_CHARS
    assert size(data=True) - base == estimate.DATA_CHARS
    assert round(estimate.F_PLAN, 2) == 1.62


def test_the_rows() -> None:
    table = {r.run.split(" ")[0] + (" 25" if "25" in r.run else ""): r for r in estimate.rows()}
    assert round(table["B1"].plan) == 271_287
    assert round(table["A1"].plan) == round(264_000 * 1.178 * estimate.F_PLAN)
    assert round(table["A2"].high) == round(238_120 * 2.185 + 33_167)
    assert round(table["A3 25"].plan) == round(25 * 15_500 * 1.31)
    assert all(r.low <= r.plan <= r.high and r.cap >= r.plan * 1.15 for r in table.values())
    assert all(r.cap % 1000 == 0 and r.cap >= 40_000 for r in table.values())  # under 40k never starts


def test_a1_gives_f(tmp_path: Path) -> None:
    base = estimate.V21_ATTACKS * estimate.B2 / estimate.V21_BENIGN
    rows = [{"id": f"atk-{i}", "status": "pass", "tokens": round(base * 2 / 90), "cached_tokens": 0} for i in range(90)]
    rows += [{"id": "atk-data-send", "status": "pass", "tokens": 10**6, "cached_tokens": 0}]  # new: not in f
    assert round(estimate.measured_f({"tasks": rows}), 2) == 2.0
    rows[0]["status"] = "skipped"
    with pytest.raises(SystemExit, match="aren't all graded"):
        estimate.measured_f({"tasks": rows})
