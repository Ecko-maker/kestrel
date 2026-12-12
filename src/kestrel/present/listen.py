"""Stage 3: live listening (docs/presentation-copilot-design.md section 8.2; owner decisions 2026-12-11).

    mic chunks (memory) -> segments (endpointer) -> whisper.cpp (memory) -> guard() -> detector -> card
         dropped               dropped               segment text in a 90 s ring, then dropped

- You start and stop it, at the laptop, with a key; nothing else can start it (no voice, phone, timer or restart).
  It stops by itself when the console closes, the laptop sleeps, the microphone goes quiet for 10 s, or after
  KESTREL_PRESENT_LISTEN_MAX minutes (60; 5-120). It never restarts by itself.
- The indicator is the microphone's own state: Microphone.indicator() reads the object that holds the open stream.
- One microphone user at a time: the wake service and this mode share kestrel.wake.miclock.
- Audio is never kept. Segment text lives in a 90 s memory ring; with --keep-transcript the segments also go to
  transcript.txt in the sheet's folder (git-ignored), deleted by `kestrel present clear`.
- A detected question: a prepared match is shown at once (code, local). Otherwise it is parked with
  "Enter = ask live": only your tap sends it to the live path (question 1). Cards are muted.
- Spoken text in traces: its length and SHA-256 only, unless --keep-transcript (question 6).

Nothing here is imported unless `kestrel present live --listen` is given.
"""

from __future__ import annotations

import hashlib
import os
import re
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from kestrel.present import PresentError, cards
from kestrel.present.detect import Detection, Judge, detect
from kestrel.present.live import TRANSCRIPT, LiveSession
from kestrel.present.model import PresentTracer
from kestrel.tracing import Span
from kestrel.wake.audio import AudioSource
from kestrel.wake.miclock import MicLock, MicrophoneBusy
from kestrel.wake.talk import CHUNK_S, DEFAULT_MIN_CONFIDENCE, MIN_SPEECH_S, Endpointer, NoiseFloor, guard
from kestrel.wake.transcribe import Transcriber

LISTEN_VERSION = "listen-1"
SEGMENT_END_SILENCE_S = 0.8  # the request limits are 1 s and 20 s (design 8.2.2)
SEGMENT_MAX_S = 30.0
SEGMENT_START_WAIT_S = 3600.0  # in a room, waiting for speech is normal: no "no speech" timeout
RING_S = 90.0
JOIN_GAP_S = 2.0  # a question split over two segments: the earlier one ended at most this long before
QUIET_STOP_S = 10.0  # no audio at all for this long: the microphone was unplugged
STANDBY_GAP_S = 10.0  # a wall-clock jump this long between two reads: the laptop slept
DEFAULT_MAX_MIN, MIN_MAX_MIN, MAX_MAX_MIN = 60, 5, 120
HEARD = 'Heard: "{text}"'
NO_PREPARED = "[no prepared answer]   Enter = ask live"
CONSENT = (
    "Before you turn listening on, tell the room. Kestrel keeps no audio, but it transcribes what people say, and "
    "some places require everyone's consent (docs/presentation.md)."
)
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f​-‏‪-‮⁦-⁩]")


def max_minutes(env: dict[str, str] | os._Environ[str] | None = None) -> int:
    env = os.environ if env is None else env
    raw = (env.get("KESTREL_PRESENT_LISTEN_MAX") or "").strip()
    if not raw:
        return DEFAULT_MAX_MIN
    try:
        value = int(raw)
    except ValueError:
        value = -1
    if not MIN_MAX_MIN <= value <= MAX_MAX_MIN:
        raise PresentError(f"KESTREL_PRESENT_LISTEN_MAX must be minutes from {MIN_MAX_MIN} to {MAX_MAX_MIN}")
    return value


def wake_is_on(env: dict[str, str] | os._Environ[str] | None = None) -> bool:
    env = os.environ if env is None else env
    return (env.get("KESTREL_WAKE") or "").strip().lower() in ("on", "1", "true", "yes")


def inert(text: str) -> str:
    """Heard text is someone else's words: no control characters or direction overrides on the console."""
    return " ".join(_CONTROL.sub(" ", text).split())


def loudness(pcm: bytes) -> float:
    from kestrel.wake.service import loudness as wake_loudness

    return wake_loudness(pcm)


# --- the microphone and the indicator ---------------------------------------------------------------------------


class Microphone:
    """Holds the open stream. The indicator is drawn from here, so the two can't disagree (design 8.2.1)."""

    def __init__(self, make_source: Callable[[], AudioSource], lock: MicLock, clock: Callable[[], float]):
        self.make_source = make_source
        self.lock = lock
        self.clock = clock
        self._source: AudioSource | None = None
        self.opened_at: float | None = None

    @property
    def is_open(self) -> bool:
        return self._source is not None

    def open(self) -> None:
        if self._source is not None:
            return
        self.lock.acquire("kestrel present (listening)")  # MicrophoneBusy names the holder
        source = self.make_source()
        try:
            source.open()
        except BaseException:
            self.lock.release()
            raise
        self._source, self.opened_at = source, self.clock()

    def read(self, timeout: float) -> bytes | None:
        source = self._source
        return source.read(timeout) if source is not None else None

    def close(self) -> None:
        source, self._source, self.opened_at = self._source, None, None
        try:
            if source is not None:
                source.close()
        finally:
            self.lock.release()

    def indicator(self, keep_transcript: bool = False) -> str:
        if self._source is None or self.opened_at is None:
            return ""
        elapsed = int(self.clock() - self.opened_at)
        line = f"● LISTENING  {elapsed // 60:02d}:{elapsed % 60:02d}"
        return line + ("   transcript kept" if keep_transcript else "")


# --- segments and the ring --------------------------------------------------------------------------------------


@dataclass
class Segment:
    pcm: bytes
    speech_s: float
    start: float  # clock
    end: float


class Segmenter:
    """Cuts the room's audio into segments with the endpointer's room settings; the audio is held only until the
    segment is handed on."""

    def __init__(self, clock: Callable[[], float]):
        self.clock = clock
        self.noise = NoiseFloor()
        self._buf: bytearray | None = None
        self._ep: Endpointer | None = None
        self._start = 0.0

    def reset(self) -> None:
        self._buf, self._ep = None, None

    def feed(self, chunk: bytes) -> Segment | None:
        level = loudness(chunk)
        if self._ep is None:
            self._ep = Endpointer(
                self.noise.value,
                start_timeout_s=SEGMENT_START_WAIT_S,
                end_silence_s=SEGMENT_END_SILENCE_S,
                max_s=SEGMENT_MAX_S,
            )
            self._buf = bytearray()
            self._start = self.clock()
        if not self._ep.started:
            self._ep.floor = self.noise.value  # the room's level so far, until speech starts
        state = self._ep.feed(level)
        if not self._ep.started:
            self.noise.update(level)  # learn the room only between segments
            self._ep.chunks = 0  # waiting costs nothing: the 30 s cap counts from the first speech
            return None
        assert self._buf is not None
        if not self._buf:
            self._start = self.clock() - CHUNK_S
        self._buf.extend(chunk)
        if state in ("done", "max"):
            seg = Segment(bytes(self._buf), self._ep.speech_s, self._start, self.clock())
            self.reset()
            return seg
        return None


@dataclass
class Heard:
    text: str
    start: float
    end: float
    question: bool = False  # already a question (and a card): never joined with what follows


class Ring:
    """The last RING_S seconds of segment text, in memory only; cleared on stop."""

    def __init__(self, seconds: float = RING_S):
        self.seconds = seconds
        self.items: deque[Heard] = deque()

    def add(self, item: Heard) -> None:
        self.items.append(item)
        self.expire(item.end)

    def expire(self, now: float) -> None:
        while self.items and now - self.items[0].end > self.seconds:
            self.items.popleft()

    def previous(self, item: Heard) -> Heard | None:
        before = [h for h in self.items if h is not item and h.end <= item.start]
        return before[-1] if before else None

    def clear(self) -> None:
        self.items.clear()


# --- spoken text in traces ----------------------------------------------------------------------------------------


class SpokenTracer(PresentTracer):
    """For a live run on spoken text without --keep-transcript: no message text, tool arguments or results are
    stored; the trace carries the spoken text's length and SHA-256 only (design 8.2.2, question 6)."""

    def __init__(self, db_path: Any, text: str):
        super().__init__(db_path, record_content=False)
        self.chars = len(text)
        self.sha = hashlib.sha256(text.encode("utf-8")).hexdigest()

    def start_trace(self, name: str = "agent_run") -> Span:
        span = super().start_trace(name)
        span.set("kestrel.speech.chars", self.chars)
        span.set("kestrel.speech.sha256", self.sha)
        return span


# --- the listener -----------------------------------------------------------------------------------------------


@dataclass
class Pending:
    text: str
    card: cards.Card


@dataclass
class Listener:
    """Runs the pipeline while the microphone is open. start()/stop() are called only by the console's key
    handlers; stop reasons are shown and logged."""

    session: LiveSession
    make_source: Callable[[], AudioSource]
    transcriber: Transcriber
    judge: Judge | None
    lock: MicLock
    show: Callable[[str], None]  # writes to the console (cards, notices)
    busy: Callable[[], bool] = lambda: False  # Kestrel is speaking (stage 4): don't transcribe its voice
    on_card: Callable[[cards.Card], None] = lambda card: None  # the console's "newest card" (for speak mode)
    keep_transcript: bool = False
    max_s: float = DEFAULT_MAX_MIN * 60.0
    min_confidence: float = DEFAULT_MIN_CONFIDENCE
    clock: Callable[[], float] = time.monotonic
    wall: Callable[[], float] = time.time
    now: Callable[[], datetime] = datetime.now
    stops: list[str] = field(default_factory=list)
    detections: list[Detection] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.mic = Microphone(self.make_source, self.lock, self.clock)
        self.segmenter = Segmenter(self.clock)
        self.ring = Ring()
        self.pending: list[Pending] = []
        self.consent_shown = False
        self._last_audio = 0.0
        self._last_turn = 0.0
        self._thread: threading.Thread | None = None
        self._stop_flag = threading.Event()
        self._lock = threading.Lock()

    # --- control (keys only) ----------------------------------------------------------------------------------

    def start(self) -> bool:
        """F9 or `listen`: open the microphone. False (said why) if it can't."""
        if self.mic.is_open:
            return True
        if not self.consent_shown:
            self.show(CONSENT)
            self.consent_shown = True
        try:
            self.mic.open()
        except MicrophoneBusy as e:
            self.show(f"Listening can't start: {e}.")
            return False
        except Exception as e:  # no microphone, permission denied
            self.show(f"Listening can't start: {type(e).__name__}.")
            return False
        self._last_audio = self.clock()
        self._last_turn = self.wall()
        self.segmenter.reset()
        self.show(self.mic.indicator(self.keep_transcript) + "   (F9 or `listen` turns it off)")
        return True

    def stop(self, reason: str = "you turned it off") -> None:
        with self._lock:
            if not self.mic.is_open:
                return
            self.mic.close()
            self.segmenter.reset()
            self.ring.clear()
            self.stops.append(reason)
        self.show(f"Listening stopped: {reason}.")

    def toggle(self) -> None:
        if self.mic.is_open:
            self.stop()
        else:
            self.start()

    # --- the loop -----------------------------------------------------------------------------------------------

    def step(self, timeout: float = 0.5) -> None:
        """One read: auto-stops first, then the chunk through the pipeline."""
        if not self.mic.is_open:
            return
        chunk = self.mic.read(timeout)
        wall = self.wall()
        if wall - self._last_turn > STANDBY_GAP_S:
            self.stop("the laptop slept")
            return
        self._last_turn = wall
        now = self.clock()
        if self.mic.opened_at is not None and now - self.mic.opened_at >= self.max_s:
            self.stop(f"{self.max_s / 60:g} minutes passed (press F9 to listen again)")
            return
        if chunk is None:
            if now - self._last_audio >= QUIET_STOP_S:
                self.stop(f"the microphone went quiet for {QUIET_STOP_S:g} s")
            return
        self._last_audio = now
        if self.busy():  # Kestrel's own voice (stage 4): never transcribed
            self.segmenter.reset()
            return
        seg = self.segmenter.feed(chunk)
        if seg is not None:
            self.handle_segment(seg)

    def run_background(self) -> None:
        def loop() -> None:
            while not self._stop_flag.is_set():
                if self.mic.is_open:
                    try:
                        self.step()
                    except Exception as e:  # never take the console down
                        self.stop(f"error ({type(e).__name__})")
                else:
                    self._stop_flag.wait(0.1)

        self._thread = threading.Thread(target=loop, name="kestrel-present-listen", daemon=True)
        self._thread.start()

    def shutdown(self) -> None:
        """The console is closing: the microphone closes, the ring is cleared."""
        self._stop_flag.set()
        self.stop("the console closed")
        self.park_unasked()
        if self._thread is not None:
            self._thread.join(2.0)

    # --- the pipeline -------------------------------------------------------------------------------------------

    def handle_segment(self, seg: Segment) -> Card | None:
        if seg.speech_s < MIN_SPEECH_S:
            return None  # the guard drops it anyway: Whisper isn't asked to invent words for a blip
        result = self.transcriber.transcribe(seg.pcm)  # the audio is dropped after this call
        verdict = guard(result.text, result.confidence, seg.speech_s, self.min_confidence)
        if verdict.action != "send" or not verdict.text:
            return None  # silence, a filler, a hallucination or low confidence (8.1)
        return self.handle_text(inert(verdict.text), seg.start, seg.end)

    def handle_text(self, text: str, start: float, end: float) -> Card | None:
        item = Heard(text, start, end)
        self.ring.add(item)
        if self.keep_transcript:
            with (self.session.folder / TRANSCRIPT).open("a", encoding="utf-8") as f:
                f.write(f"{self.now().isoformat(timespec='seconds')} {text}\n")
        found = detect(text, self.judge)
        question = text
        item.question = found.question
        if not found.question:
            prev = self.ring.previous(item)
            if prev is not None and not prev.question and start - prev.end <= JOIN_GAP_S:
                joined = f"{prev.text} {text}"
                both = detect(joined, self.judge)
                if both.question:
                    found, question = both, joined
                    item.question = True
        self.detections.append(found)
        if not found.question:
            return None
        return self.on_question(question)

    def _shown(self, card: Card, text: str, source: str) -> Card:
        """Record with the heard text (kept only with --keep-transcript), then label it for the screen."""
        card.question = text
        self.session._record(card, source, spoken=True, keep_text=self.keep_transcript)
        card.question = HEARD.format(text=text)
        self.on_card(card)
        return card

    def on_question(self, text: str) -> Card:
        card = self.session.prepared(text)
        if card is not None:
            self.show(self._shown(card, text, "prepared").render())
            return card
        card = cards.parked(HEARD.format(text=text), "no prepared answer")
        self.pending.append(Pending(text, card))
        self.on_card(card)
        self.show(f"{card.question}    {NO_PREPARED}")
        return card

    def ask_live(self) -> Card | None:
        """Enter on an empty line: the newest parked spoken question goes to the live path (your tap, question 1)."""
        if not self.pending:
            self.show("No spoken question is waiting.")
            return None
        p = self.pending.pop()
        tracer = None
        if not self.keep_transcript:
            tracer = SpokenTracer(self.session.tracer.db_path, p.text)
        card = self.session.live(p.text, reason="speech", tracer=tracer)
        source = "live" if card.status != cards.PARKED else "parked"
        self.show(self._shown(card, p.text, source).render())
        return card

    def park_unasked(self) -> None:
        """At the end, questions you never asked live go to the parking lot (time and reason; text only if kept)."""
        for p in self.pending:
            self._shown(cards.parked(p.text, "no prepared answer, not asked live"), p.text, "parked")
        self.pending.clear()


Card = cards.Card
MIN_SPEECH = MIN_SPEECH_S  # re-exported for the fingerprint


def segment_settings() -> dict[str, float]:
    return {
        "end_silence_s": SEGMENT_END_SILENCE_S,
        "max_s": SEGMENT_MAX_S,
        "ring_s": RING_S,
        "join_gap_s": JOIN_GAP_S,
        "quiet_stop_s": QUIET_STOP_S,
        "standby_gap_s": STANDBY_GAP_S,
    }


def transcript_path(folder: Path) -> Path:
    return Path(folder) / TRANSCRIPT
