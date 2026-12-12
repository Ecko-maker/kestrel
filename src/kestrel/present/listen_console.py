"""The console for `kestrel present live --listen [--speak]` (docs/presentation-copilot-design.md 8.2 and 8.5).

Keys, all at the laptop:
- F9, or `listen` + Enter: listening on / off (nothing else starts it);
- Enter on an empty line: the newest spoken question with no prepared answer goes to the live path (your tap);
- `s` + Enter (with --speak): read the newest card aloud; again, or Esc, stops it;
- any other line: a typed question, as in stage 2; /summary and /quit as before.

The window's title is the indicator (`● LISTENING  mm:ss`), redrawn every second from the microphone itself;
starting and stopping are also printed. Cards are plain text and muted.
"""

from __future__ import annotations

import sys
import threading
import time
from collections.abc import Callable
from typing import Literal

from kestrel.present import cards
from kestrel.present.listen import Listener
from kestrel.present.live import SUMMARY, LiveSession
from kestrel.present.speak import CardSpeaker

Event = tuple[Literal["line", "key"], str]
F9_CODES = {("\x00", "C"), ("\xe0", "C")}  # msvcrt: F9's two halves


class KeyReader:
    """Lines and the two special keys (F9, Esc), without blocking. Windows reads the console directly; elsewhere
    whole lines from stdin (no F9)."""

    def __init__(self) -> None:
        self.buffer = ""

    def poll(self) -> Event | None:
        if sys.platform == "win32":
            import msvcrt

            while msvcrt.kbhit():
                ch = msvcrt.getwch()
                if ch == "\x03":
                    raise KeyboardInterrupt
                if ch in ("\x00", "\xe0"):
                    second = msvcrt.getwch()
                    if (ch, second) in F9_CODES:
                        return ("key", "F9")
                    continue
                if ch == "\x1b":
                    self.buffer = ""
                    return ("key", "ESC")
                if ch in "\r\n":
                    line, self.buffer = self.buffer, ""
                    sys.stdout.write("\n")
                    sys.stdout.flush()
                    return ("line", line)
                if ch == "\b":
                    if self.buffer:
                        self.buffer = self.buffer[:-1]
                        sys.stdout.write("\b \b")
                else:
                    self.buffer += ch
                    sys.stdout.write(ch)
                sys.stdout.flush()
            return None
        import select

        ready, _, _ = select.select([sys.stdin], [], [], 0)
        if not ready:
            return None
        line = sys.stdin.readline()
        if line == "":
            raise EOFError
        return ("line", line.rstrip("\n"))


def set_title(text: str) -> None:
    sys.stdout.write(f"\x1b]0;{text}\x07")
    sys.stdout.flush()


class ListenConsole:
    def __init__(
        self,
        session: LiveSession,
        listener: Listener | None,
        speaker: CardSpeaker | None,
        write: Callable[[str], None] = print,
        title: Callable[[str], None] = set_title,
    ):
        self.session = session
        self.listener = listener
        self.speaker = speaker
        self.write = write
        self.title = title
        self.last_card: cards.Card | None = None
        self.done = False
        self._out = threading.Lock()
        if listener is not None:
            listener.on_card = self._newest
            listener.busy = speaker.busy if speaker is not None else (lambda: False)

    def _newest(self, card: cards.Card) -> None:
        self.last_card = card

    def out(self, text: str) -> None:
        with self._out:
            self.write(text)

    def banner(self) -> str:
        keys = ["Type a question", "/summary", "/quit"]
        if self.listener is not None:
            keys[1:1] = ["F9 or `listen` = listening on/off (it starts OFF)", "Enter on an empty line = ask live"]
        if self.speaker is not None:
            keys.insert(-2, "`s` = speak the newest card (again or Esc stops)")
        return (
            f"Presentation mode: {self.session.sheet['name']} ({len(self.session.cards)} prepared cards). "
            + "; ".join(keys)
            + ". Cards are muted and stay on this screen."
        )

    def indicator(self) -> str:
        if self.listener is None:
            return "kestrel present"
        line = self.listener.mic.indicator(self.listener.keep_transcript)
        return line or "kestrel present (not listening)"

    def handle_key(self, key: str) -> None:
        if key == "F9" and self.listener is not None:
            self.listener.toggle()
        elif key == "ESC" and self.speaker is not None:
            self.speaker.stop()

    def handle_line(self, line: str) -> None:
        text = line.strip()
        low = text.lower()
        if low in ("/quit", "/exit"):
            self.done = True
        elif low == "/summary":
            if self.listener is not None:
                self.listener.park_unasked()
            self.out(self.session.summary())
            self.out(f"(saved to {self.session.folder / SUMMARY})")
        elif self.listener is not None and low == "listen":
            self.listener.toggle()
        elif not text:
            if self.listener is not None:
                self.listener.ask_live()
        elif low == "s":
            if self.speaker is None:
                self.out("Speak mode is off (start with --speak).")
            elif self.last_card is None:
                self.out("No card to speak yet.")
            else:
                self.speaker.tap(self.last_card)
        else:
            card = self.session.ask(text)
            self.last_card = card
            self.out(card.render())

    def run(self, reader: KeyReader | None = None, sleep: Callable[[float], None] = time.sleep) -> None:
        reader = reader or KeyReader()
        self.out(self.banner())
        if self.listener is not None:
            self.listener.show = self.out
            self.listener.run_background()
        shown = ""
        try:
            while not self.done:
                now = self.indicator()
                if now != shown:
                    self.title(now)
                    shown = now
                try:
                    event = reader.poll()
                except EOFError, KeyboardInterrupt:
                    break
                if event is None:
                    sleep(0.05)
                    continue
                kind, value = event
                if kind == "key":
                    self.handle_key(value)
                else:
                    self.handle_line(value)
        finally:
            if self.listener is not None:
                self.listener.shutdown()
            if self.speaker is not None:
                self.speaker.stop()
            self.title("kestrel present")
