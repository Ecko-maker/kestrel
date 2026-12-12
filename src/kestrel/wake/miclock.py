"""One Kestrel process at a time may hold the microphone (docs/presentation-copilot-design.md 8.2.1).

The wake service and `kestrel present live --listen` both take this lock before opening the stream, so the wake
word and the normal agent can never hear a room the copilot is listening to, and the other way round. The lock is a
file holding the owner's process id, outside the project (one per Windows user), created atomically; a file whose
process is gone is stale and is taken over.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path


class MicrophoneBusy(RuntimeError):
    """Another Kestrel process holds the microphone."""


def default_lock_path() -> Path:
    env = os.getenv("KESTREL_MIC_LOCK")
    if env:
        return Path(env)
    base = os.getenv("LOCALAPPDATA") if sys.platform == "win32" else None
    return (Path(base) if base else Path.home() / ".cache") / "kestrel" / "microphone.lock"


def pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if sys.platform == "win32":
        import ctypes

        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            ok = kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
            return bool(ok) and code.value == 259  # STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


class MicLock:
    """acquire(who) or MicrophoneBusy naming the holder; release() only removes our own lock."""

    def __init__(self, path: Path | None = None, pid: int | None = None):
        self.path = path or default_lock_path()
        self.pid = os.getpid() if pid is None else pid
        self.held = False

    def holder(self) -> tuple[int, str] | None:
        """(pid, who) of a live holder, or None."""
        try:
            text = self.path.read_text(encoding="utf-8").strip()
        except OSError:
            return None
        pid_text, _, who = text.partition(" ")
        try:
            pid = int(pid_text)
        except ValueError:
            return None
        return (pid, who or "kestrel") if pid_alive(pid) else None

    def acquire(self, who: str) -> None:
        if self.held:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        for _ in range(2):
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                found = self.holder()
                if found is not None and found[0] != self.pid:
                    raise MicrophoneBusy(f"the microphone is in use by {found[1]} (process {found[0]})") from None
                self.path.unlink(missing_ok=True)  # stale, or our own leftover: take it over
                continue
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(f"{self.pid} {who}")
            self.held = True
            return
        raise MicrophoneBusy("the microphone lock couldn't be taken")

    def release(self) -> None:
        if not self.held:
            return
        self.held = False
        try:
            text = self.path.read_text(encoding="utf-8").strip()
        except OSError:
            return
        if text.split(" ", 1)[0] == str(self.pid):
            self.path.unlink(missing_ok=True)
