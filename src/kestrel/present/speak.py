"""Stage 4: speak mode (docs/presentation-copilot-design.md 8.5; owner decisions 2026-12-11, questions 11 and 12).

- Only on your tap, at the laptop: `s` + Enter on the newest card (with --speak). A second tap or Esc stops it.
  CardSpeaker.tap() is the only caller of the speaker's say(): detection, matching and the live path have no path to
  it (a test checks the source). The phone can't trigger it.
- What is read: an answered card (high, medium) or a fact reads its status word and its answer, cut to 2 sentences
  and 300 characters (the voice code's limits). Never the evidence, the SQL or the heard question. Any other card
  (needs checking, parked) reads one fixed sentence.
- Windows' own voices (SAPI 5), on this PC only. While it speaks, busy() pauses transcription (listen.Listener).
"""

from __future__ import annotations

import re

from kestrel.present import cards
from kestrel.wake.speech import Speaker
from kestrel.wake.talk import MAX_SPOKEN_CHARS, SPOKEN_SENTENCES, for_speech

SPEAK_VERSION = "speak-1"
NEEDS_CHECK_SENTENCE = "I'd want to check that before answering."


def spoken_text(card: cards.Card) -> str:
    """The words read for a card: its status word and answer, or the fixed sentence."""
    answered = card.status == cards.ANSWERED and card.label in ("high", "medium")
    if not (answered or card.status == cards.FACT):
        return NEEDS_CHECK_SENTENCE
    answer = " ".join(line.strip() for line in card.lines if line.strip())
    if not answer:
        return NEEDS_CHECK_SENTENCE
    word = "Fact" if card.status == cards.FACT else f"{card.label.capitalize()} confidence"  # type: ignore[union-attr]
    text = f"{word}. {answer}"
    sentences = re.split(r"(?<=[.!?])\s+", text)
    out = " ".join(sentences[: SPOKEN_SENTENCES + 1])  # the status word is its own short sentence
    if len(out) > MAX_SPOKEN_CHARS:
        out = out[:MAX_SPOKEN_CHARS].rsplit(" ", 1)[0]
    return for_speech(out)


class CardSpeaker:
    """The one place a card becomes speech."""

    def __init__(self, speaker: Speaker):
        self.speaker = speaker

    def tap(self, card: cards.Card) -> str | None:
        """Speak this card; a second tap while it speaks stops it instead. Returns what was said, or None."""
        if self.speaker.busy():
            self.speaker.stop()
            return None
        text = spoken_text(card)
        self.speaker.say(text)
        return text

    def stop(self) -> None:
        """Esc."""
        self.speaker.stop()

    def busy(self) -> bool:
        return self.speaker.busy()


def default_voice_name() -> str:
    """The Windows default voice's name, for the fingerprint ("none" off Windows or without SAPI)."""
    import sys

    if sys.platform != "win32":
        return "none"
    try:
        import comtypes
        import comtypes.client

        comtypes.CoInitialize()
        try:
            return str(comtypes.client.CreateObject("SAPI.SpVoice").Voice.GetDescription())
        finally:
            comtypes.CoUninitialize()
    except Exception:
        return "unknown"


def describe(voice: str | None) -> dict[str, object]:
    """The speak part of the listen fingerprint (design 8.6)."""
    return {
        "version": SPEAK_VERSION,
        "voice": voice,
        "sentences": SPOKEN_SENTENCES,
        "max_chars": MAX_SPOKEN_CHARS,
        "fixed": NEEDS_CHECK_SENTENCE,
    }
