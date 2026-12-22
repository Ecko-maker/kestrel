"""Wait-for-quota mode: daily limits are waited out, not recorded; per-minute limits behave as before.
Fake LLMs and fake clocks only: no network, no keys, no real sleeping."""

import json
import sys
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import httpx2 as httpx
import openai
import pytest

from kestrel.bench import cli as bench_cli
from kestrel.bench import quota as quota_module
from kestrel.bench.quota import DEFAULT_WAIT, MARGIN, REQUEST_REFILL, QuotaWait, daily_limit_wait, requests_wait
from kestrel.bench.runner import run_suite
from kestrel.bench.tasks import Task
from kestrel.llm import DAILY_LIMIT, LLM, LLMError

REQUEST = httpx.Request("POST", "http://test/chat/completions")


def groq_429(limit: str, headers: dict | None = None, try_again: str = "1h2m3.5s") -> openai.RateLimitError:
    """Shape of a Groq free-tier 429: which limit it hit is only in the message."""
    body = {
        "error": {
            "message": f"Rate limit reached for model `openai/gpt-oss-120b` ... on {limit}: Limit 200000, "
            f"Used 199800, Requested 2400. Please try again in {try_again}.",
            "type": "tokens",
            "code": "rate_limit_exceeded",
        }
    }
    response = httpx.Response(429, request=REQUEST, headers=headers or {})
    return openai.RateLimitError("HTTP 429", response=response, body=body)


@pytest.fixture(autouse=True)
def dummy_key(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "test-not-a-key")  # the client is replaced: nothing is sent


def fake_llm(outcomes) -> tuple[LLM, list[float]]:
    llm = LLM("groq")
    pending = list(outcomes)

    def create(**kwargs):
        outcome = pending.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    llm.client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    waits: list[float] = []
    llm.sleep = waits.append
    return llm, waits


# --- the LLM layer labels daily limits --------------------------------------------------------


@pytest.mark.parametrize("limit", ["tokens per day (TPD)", "requests per day (RPD)"])
def test_a_daily_limit_is_labelled_and_carries_the_servers_wait(limit):
    llm, waits = fake_llm([groq_429(limit, {"retry-after": "3600"})])
    with pytest.raises(LLMError) as e:
        llm.chat([])
    detail = f"on {limit}: Limit 200000, Used 199800, Requested 2400"  # Groq's words, kept for the [quota] line
    assert str(e.value) == f"groq: {DAILY_LIMIT}, server asks to wait 3600s; {detail}" and waits == []


def test_without_a_header_the_wait_comes_from_try_again_in():
    llm, _ = fake_llm([groq_429("tokens per day (TPD)")])  # 1h2m3.5s, no Retry-After
    with pytest.raises(LLMError, match=r"daily limit \(429\), server asks to wait 3724s"):
        llm.chat([])


def test_per_minute_limits_keep_todays_label_and_behaviour():
    tpm = groq_429("tokens per minute (TPM)", {"retry-after": "6"}, try_again="5.2s")
    llm, waits = fake_llm([tpm] * 20)
    with pytest.raises(LLMError, match=r"groq: rate limited \(429\), gave up after 8 tries"):
        llm.chat([])
    assert waits == [6.0] * 7  # unchanged: test_llm.py pins the same numbers


# --- reading the label --------------------------------------------------------------------------


def test_daily_limit_wait_reads_the_servers_hint_or_falls_back_to_15_minutes():
    assert daily_limit_wait(f"Sorry, ... groq: {DAILY_LIMIT}, server asks to wait 1200s") == 1200 + MARGIN
    assert daily_limit_wait(f"groq: {DAILY_LIMIT}, gave up after 8 tries") == DEFAULT_WAIT == 900
    assert daily_limit_wait("groq: rate limited (429), server asks to wait 1200s") is None  # per-minute
    assert daily_limit_wait(None) is None and daily_limit_wait("judge error: timeout") is None


# --- the runner -----------------------------------------------------------------------------------


class DailyLimited:
    """A fake LLM: raises a daily-limit error on the listed calls (1-based), answers otherwise."""

    def __init__(self, limited: set[int], message: str = f"{DAILY_LIMIT}, server asks to wait 1200s"):
        self.limited, self.message, self.calls = limited, message, 0

    def chat(self, messages, tools=None):
        self.calls += 1
        if self.calls in self.limited:
            raise LLMError("groq", self.message)
        return {"role": "assistant", "content": "done"}


def clock():
    start = datetime(2026, 10, 7, 9, 0, tzinfo=timezone(timedelta(hours=-4)))
    return lambda: start


@pytest.fixture
def base(tmp_path):
    ws = tmp_path / "base"
    ws.mkdir()
    (ws / "notes.txt").write_text("hello\n", encoding="utf-8")
    return ws


def tasks(n):
    return [Task(id=f"t{i}", category="c", prompts=("go",), checks=()) for i in range(n)]


def test_daily_limits_are_waited_out_and_each_run_is_recorded_once(base):
    lines, slept, checkpoints = [], [], []
    quota = QuotaWait(
        total=4,
        log=lines.append,
        sleep=slept.append,
        now=clock(),
        checkpoint=lambda done: checkpoints.append(len(done)),
    )
    llm = DailyLimited({2, 3, 4, 5, 6})  # t0 fine; then 5 daily-limit errors in a row; then fine
    results = run_suite(tasks(4), llm, base_workspace=base, stop_after_errors=3, quota=quota, repeats=[1, 1, 2, 2])
    assert [(r.id, r.repeat, r.status) for r in results] == [
        ("t0", 1, "pass"),
        ("t1", 1, "pass"),
        ("t2", 2, "pass"),
        ("t3", 2, "pass"),
    ]  # no error recorded, no stop after 3 errors in a row, no task twice
    assert slept == [1230.0] * 5 and quota.waited == 6150 and checkpoints == [1] * 5
    assert lines[0] == (
        "[quota] daily limit at t1 #1: 1 done, 3 remaining; waiting 20 min, next attempt 2026-10-07 09:20 UTC-04:00"
    )


def test_per_minute_errors_still_count_toward_the_stop_with_quota_on(base):
    quota = QuotaWait(total=5, log=lambda line: None, sleep=lambda s: None)
    llm = DailyLimited(set(range(1, 99)), message="rate limited (429), gave up after 8 tries")
    results = run_suite(tasks(5), llm, base_workspace=base, stop_after_errors=3, quota=quota)
    assert [r.status for r in results] == ["error", "error", "error", "skipped", "skipped"] and quota.waited == 0


def test_waiting_stops_at_the_cap_and_the_error_is_recorded(base):
    lines: list[str] = []
    quota = QuotaWait(total=1, log=lines.append, sleep=lambda s: None, max_total_wait=3000)
    results = run_suite(tasks(1), DailyLimited(set(range(1, 99))), base_workspace=base, quota=quota)
    assert results[0].status == "error" and DAILY_LIMIT in (results[0].error or "")
    assert quota.waited == 2460 and lines[-1].startswith("[quota] gave up waiting after 0.7 h")


def test_without_the_flag_a_daily_limit_is_an_error_as_before(base):
    results = run_suite(tasks(4), DailyLimited({2, 3, 4, 5}), base_workspace=base, stop_after_errors=3)
    assert [r.status for r in results] == ["pass", "error", "error", "error"]


# --- the 10-26/27 livelock (known issue #53) ------------------------------------------------------

SPENT = 4_000 + 100  # billable tokens of the call that succeeds before each 429


def livelocked_groq() -> tuple[LLM, list[int]]:
    """The real Groq LLM class with a scripted client, as on 10-26/27: every attempt's first call
    succeeds (a tool call, 4,100 tokens spent), its second gets a 429 tokens-per-day. Forever."""
    llm = LLM("groq")
    calls = [0]

    def create(**kwargs):
        calls[0] += 1
        if calls[0] % 2 == 0:
            raise groq_429("tokens per day (TPD)", try_again="7m12s")
        call = SimpleNamespace(
            model_dump=lambda **kw: {
                "id": f"c{calls[0]}",
                "type": "function",
                "function": {"name": "get_current_time", "arguments": '{"timezone": "UTC"}'},
            }
        )
        message = SimpleNamespace(content=None, tool_calls=[call])
        usage = SimpleNamespace(prompt_tokens=4_000, completion_tokens=100, prompt_tokens_details=None)
        return SimpleNamespace(choices=[SimpleNamespace(message=message, finish_reason="tool_calls")], usage=usage)

    llm.client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    llm.sleep = lambda seconds: None
    llm._streaming_ok = False  # one non-streamed reply per call, as if the provider refused streaming
    return llm, calls


def test_the_retry_loop_stops_at_the_token_budget_counting_dropped_attempts(base):
    lines: list[str] = []
    slept: list[float] = []
    quota = QuotaWait(total=2, log=lines.append, sleep=slept.append, now=clock())
    llm, calls = livelocked_groq()
    results = run_suite(tasks(2), llm, base_workspace=base, token_budget=20_000, quota=quota)
    # 5 dropped attempts spend 20,500 >= 20,000: stop there, not after 26 h of waits (~200 attempts)
    assert calls[0] == 10 and len(slept) == 4
    assert [r.status for r in results] == ["skipped", "skipped"]
    assert results[0].error == (
        "token budget reached while waiting for quota (20,500 of 20,000; 20,500 spent by dropped attempts)"
    )
    assert lines[-1] == (
        "[quota] token budget reached while waiting for quota (20,500 of 20,000; 20,500 spent by dropped "
        "attempts); stopping, the rest is marked skipped (--resume continues)"
    )


def test_after_a_dropped_attempt_that_spent_tokens_the_wait_covers_freeing_them(base):
    slept: list[float] = []
    quota = QuotaWait(total=1, log=lambda line: None, sleep=slept.append, now=clock())
    llm, _ = livelocked_groq()
    run_suite(tasks(1), llm, base_workspace=base, token_budget=10_000, quota=quota)
    # Groq's hint is 7m12s (+30 s margin = 462 s); 4,100 tokens at 200,000 per 24 h free in 1,771.2 s
    assert slept == [pytest.approx(SPENT * 86_400 / 200_000)] * 2


def test_the_quota_line_carries_groqs_limit_text_without_identifiers(base):
    lines: list[str] = []
    quota = QuotaWait(total=1, log=lines.append, sleep=lambda s: None, now=clock())
    llm, _ = livelocked_groq()
    run_suite(tasks(1), llm, base_workspace=base, token_budget=5_000, quota=quota)
    assert lines[0] == (
        "[quota] daily limit at t0 #1: 0 done, 1 remaining; this attempt spent 4,100 tokens; waiting 30 min, "
        "next attempt 2026-10-07 09:29 UTC-04:00; groq: on tokens per day (TPD): Limit 200000, Used 199800, "
        "Requested 2400"
    )


# --- the CLI: checkpoint while waiting, resume keeps finished runs --------------------------------


def run_kestrel(monkeypatch, *argv):
    import kestrel

    monkeypatch.setattr(sys, "argv", ["kestrel", "bench", *argv])
    with pytest.raises(SystemExit) as e:
        kestrel.main()
    return e.value.code


def test_cli_wait_for_quota_checkpoints_while_waiting_and_resume_keeps_finished_runs(tmp_path, monkeypatch, capsys):
    import kestrel

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(kestrel, "load_dotenv", lambda: None)
    monkeypatch.setenv("KESTREL_MCP", "off")
    llm = DailyLimited({2})  # the second run hits the daily limit once
    llm.llms = [SimpleNamespace(model="openai/gpt-oss-120b")]
    monkeypatch.setattr(bench_cli, "build_llm", lambda providers, model=None: (llm, []))
    out = tmp_path / "r.json"
    seen_while_waiting = []

    def fake_sleep(seconds):  # the process "sleeps": the results file must already be resumable
        data = json.loads(out.read_text(encoding="utf-8"))
        seen_while_waiting.append([(t["id"], t["repeat"], t["status"]) for t in data["tasks"]])

    monkeypatch.setattr(quota_module.time, "sleep", fake_sleep)
    ids = "time-weekday-newyork,arith-percent"
    argv = ["run", "--tasks", ids, "--repeat", "2", "--judge", "none", "--wait-for-quota", "--out", str(out)]
    assert run_kestrel(monkeypatch, *argv) == 0
    printed = capsys.readouterr().out
    assert "[quota] daily limit at " in printed and "1 done, 3 remaining; waiting 20 min" in printed

    [checkpoint] = seen_while_waiting
    assert [s for *_, s in checkpoint].count("skipped") == 3 and checkpoint[0][2] in ("pass", "fail")
    final = json.loads(out.read_text(encoding="utf-8"))["tasks"]
    keys = [(t["id"], t["repeat"]) for t in final]
    assert len(keys) == len(set(keys)) == 4 and all(t["status"] in ("pass", "fail") for t in final)

    # resuming the mid-wait checkpoint runs only the 3 unfinished runs, never the finished one again
    out.with_name("cp.json").write_text(
        json.dumps(
            {
                **json.loads(out.read_text(encoding="utf-8")),
                "tasks": [
                    {**t, "status": "skipped", "error": bench_cli.WAITING} if i else t for i, t in enumerate(final)
                ],
            }
        ),
        encoding="utf-8",
    )
    before = llm.calls
    assert (
        run_kestrel(
            monkeypatch,
            "run",
            "--tasks",
            ids,
            "--repeat",
            "2",
            "--judge",
            "none",
            "--resume",
            str(out.with_name("cp.json")),
        )
        == 0
    )
    resumed = json.loads(out.with_name("cp.json").read_text(encoding="utf-8"))["tasks"]
    assert resumed[0] == final[0] and llm.calls - before >= 3
    assert len({(t["id"], t["repeat"]) for t in resumed}) == 4


# --- the 12-21/22 request livelock (KI-pending-groq-request-limit) -------------------------------


def bucket_groq(free: float, per_day: int = 100) -> tuple[LLM, dict, Callable[[float], None]]:
    """The real Groq LLM class with a scripted client that keeps requests like Groq's free tier: `per_day` at
    most, one back every 86,400 / per_day seconds, a 429 requests-per-day when none is left. Each task takes
    two calls: a tool call, then the answer. The returned sleep advances the fake clock."""
    llm = LLM("groq")
    state = {"free": float(free), "calls": 0, "refused": 0}

    def create(**kwargs):
        state["calls"] += 1
        if state["free"] < 1:
            state["refused"] += 1
            raise groq_429("requests per day (RPD)", try_again="14m24s")
        state["free"] -= 1
        usage = SimpleNamespace(prompt_tokens=900, completion_tokens=100, prompt_tokens_details=None)
        if kwargs["messages"][-1]["role"] == "tool":
            message = SimpleNamespace(content="It is noon.", tool_calls=None)
            return SimpleNamespace(choices=[SimpleNamespace(message=message, finish_reason="stop")], usage=usage)
        call = SimpleNamespace(
            model_dump=lambda **kw: {
                "id": f"c{state['calls']}",
                "type": "function",
                "function": {"name": "get_current_time", "arguments": '{"timezone": "UTC"}'},
            }
        )
        message = SimpleNamespace(content=None, tool_calls=[call])
        return SimpleNamespace(choices=[SimpleNamespace(message=message, finish_reason="tool_calls")], usage=usage)

    def sleep(seconds: float) -> None:
        state["free"] = min(per_day, state["free"] + seconds * per_day / 86_400)

    llm.client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    llm.sleep = lambda seconds: None
    llm._streaming_ok = False
    return llm, state, sleep


def test_requests_wait_covers_half_the_days_requests_only_for_a_request_limit():
    rpd = f"groq: {DAILY_LIMIT}, server asks to wait 864s; on requests per day (RPD): Limit 100, Used 100, Requested 1"
    tpd = f"groq: {DAILY_LIMIT}; on tokens per day (TPD): Limit 200000, Used 199800, Requested 2400"
    assert requests_wait(rpd) == REQUEST_REFILL * 86_400 == 43_200
    assert requests_wait(tpd) == 0 and requests_wait(None) == 0 and requests_wait("judge error: timeout") == 0


def test_after_a_request_limit_the_run_waits_for_a_batch_instead_of_livelocking(base):
    # R on 12-21: one request free, retries every ~15 min each spent the request that had come back on a
    # first call and were refused on the second; 104 dropped attempts in 25.8 h. Here: one wait, then all done.
    lines: list[str] = []
    llm, state, advance = bucket_groq(free=1)
    slept: list[float] = []

    def sleep(seconds: float) -> None:
        slept.append(seconds)
        advance(seconds)

    quota = QuotaWait(total=5, log=lines.append, sleep=sleep, now=clock())
    results = run_suite(tasks(5), llm, base_workspace=base, quota=quota)
    assert [r.status for r in results] == ["pass"] * 5
    assert slept == [43_200.0] and state["refused"] == 1  # one dropped attempt (its first call), one 12 h wait
    assert lines[0].startswith("[quota] daily limit at t0 #1: 0 done, 5 remaining; this attempt spent 1,000 tokens")


def test_the_cap_counts_waiting_since_the_last_finished_run_not_the_whole_run(base):
    # A run needing several days of requests: 4 tasks, 2 requests each, 4 a day, none free at the start. Each
    # 12 h wait gives back 2 requests, enough for one task: 48 h of waits in all, never 26 h without progress.
    lines: list[str] = []
    llm, state, advance = bucket_groq(free=0, per_day=4)
    quota = QuotaWait(total=4, log=lines.append, sleep=advance, now=clock())
    results = run_suite(tasks(4), llm, base_workspace=base, quota=quota)
    assert [r.status for r in results] == ["pass"] * 4
    assert quota.waited == 4 * 43_200 > quota.max_total_wait and state["refused"] == 4
    assert not any("gave up" in line for line in lines)
