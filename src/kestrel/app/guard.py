"""Groq paused while a measurement runs (design section 3.3, owner decision Q8: the next turn is refused).

A lock counts only when the PID it names is running: the rule data_queue.ps1 itself applies, so a lock left
behind by a killed window doesn't block chat. Only the lock files below are read, a few bytes each. The queue's
log and results files are never opened: an open handle on data-queue.log makes Windows PowerShell 5.1's
Add-Content fail and stops the queue (2026-12-13).
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path

from kestrel.bench.lock import pid_alive

DEFAULT_RUNS_DIR = Path("..") / "kestrel-runs"
QUEUE_LOCKS = ("data-queue.lock", "google-before-queue.lock", "google-after-queue.lock")
BENCH_LOCK_GLOB = "*.json.lock"  # one `kestrel bench run`
GROQ_MODELS = ("groq", "routed")  # routed's teacher is groq


@dataclass(frozen=True)
class LiveLock:
    name: str
    pid: int


def results_dir(env: dict[str, str] | None = None) -> Path:
    env = dict(os.environ) if env is None else env
    base = (env.get("KESTREL_RUNS_DIR") or "").strip()
    return (Path(base) if base else DEFAULT_RUNS_DIR) / "evals" / "results"


def lock_paths(folder: Path) -> list[Path]:
    """Exactly the files the guard may read: the queue locks and the bench run locks, nothing else."""
    if not folder.is_dir():
        return []
    paths = [folder / name for name in QUEUE_LOCKS if (folder / name).is_file()]
    return paths + sorted(p for p in folder.glob(BENCH_LOCK_GLOB) if p.is_file())


def read_pid(path: Path) -> int | None:
    """A queue lock holds the PID as text; a bench lock holds JSON with "pid". Anything else: None."""
    try:
        text = path.read_text(encoding="utf-8-sig", errors="replace")[:4096].strip()
    except OSError:
        return None
    if text.isdigit():
        return int(text)
    try:
        value = json.loads(text)
    except ValueError:
        return None
    pid = value.get("pid") if isinstance(value, dict) else None
    return pid if isinstance(pid, int) else None


def live_lock(folder: Path | None = None) -> LiveLock | None:
    """The first lock whose PID is running, or None."""
    for path in lock_paths(results_dir() if folder is None else folder):
        pid = read_pid(path)
        if pid is not None and pid_alive(pid):
            return LiveLock(path.name, pid)
    return None


def pause_message(lock: LiveLock) -> str:
    return (
        f"Groq is paused while a measurement runs ({lock.name}). Pick another model in Settings; "
        "that starts a new conversation."
    )
