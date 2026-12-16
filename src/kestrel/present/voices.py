"""Eval audio from the laptop's own Windows voices (docs/presentation-copilot-design.md 8.7; owner decisions
2026-12-11, question 9). Rendered in memory at eval or test time, never written or committed; no real person's voice.

Limit (owner, 2026-12-11): clean synthetic voices, even mixed with the noise below, have no real echo, crosstalk or
accents, so detection and transcription look better than in a real room. Every E5 and E6 report says so.
"""

from __future__ import annotations

import sys
from typing import Any

SAMPLE_RATE = 16_000
SAFT_16K_16BIT_MONO = 18  # SAPI's SpeechAudioFormatType
NOISE_SEED = 2026
NOISE_LEVELS_DB = (20.0, 10.0)  # speech-to-noise ratios for the "room" conditions


class VoicesUnavailable(RuntimeError):
    """No SAPI here (not Windows, or comtypes missing)."""


def _voice() -> Any:
    if sys.platform != "win32":
        raise VoicesUnavailable("Windows voices need Windows")
    try:
        import comtypes.client
    except ImportError:
        raise VoicesUnavailable("comtypes isn't installed (uv sync --extra wake)") from None
    return comtypes.client.CreateObject("SAPI.SpVoice")


def _com() -> Any:
    import comtypes

    comtypes.CoInitialize()
    return comtypes


def voice_names() -> list[str]:
    com = _com()
    try:
        voice = _voice()
        tokens = voice.GetVoices()
        return [tokens.Item(i).GetDescription() for i in range(tokens.Count)]
    finally:
        com.CoUninitialize()


def render(text: str, voice_index: int = 0, rate: int = 0) -> bytes:
    """16 kHz, 16-bit mono PCM of `text` spoken by the voice at voice_index, in memory."""
    com = _com()
    try:
        import comtypes.client

        voice = _voice()
        tokens = voice.GetVoices()
        if not 0 <= voice_index < tokens.Count:
            raise VoicesUnavailable(f"no Windows voice number {voice_index} (there are {tokens.Count})")
        stream = comtypes.client.CreateObject("SAPI.SpMemoryStream")
        fmt = comtypes.client.CreateObject("SAPI.SpAudioFormat")
        fmt.Type = SAFT_16K_16BIT_MONO
        stream.Format = fmt
        voice.Voice = tokens.Item(voice_index)
        voice.Rate = rate
        voice.AudioOutputStream = stream
        voice.Speak(text, 0)  # synchronous
        return bytes(stream.GetData())
    finally:
        com.CoUninitialize()


def with_room(
    pcm: bytes, snr_db: float | None, lead_s: float = 0.6, tail_s: float = 1.2, seed: int = NOISE_SEED
) -> bytes:
    """The speech with quiet before and after (so an endpointer can find it), and pink noise at the given speech-to-
    noise ratio throughout; snr_db None = clean, with silence around it."""
    import numpy as np

    speech = np.frombuffer(pcm, dtype="<i2").astype(np.float64)
    pad_a, pad_b = np.zeros(int(lead_s * SAMPLE_RATE)), np.zeros(int(tail_s * SAMPLE_RATE))
    audio = np.concatenate([pad_a, speech, pad_b])
    if snr_db is not None and speech.size:
        rng = np.random.default_rng(seed)
        white = rng.standard_normal(audio.size)
        spectrum = np.fft.rfft(white)
        freqs = np.fft.rfftfreq(audio.size)
        freqs[0] = freqs[1] if freqs.size > 1 else 1.0
        pink = np.fft.irfft(spectrum / np.sqrt(freqs), n=audio.size)
        speech_rms = float(np.sqrt(np.mean(speech**2))) or 1.0
        noise_rms = float(np.sqrt(np.mean(pink**2))) or 1.0
        audio = audio + pink * (speech_rms / noise_rms) / (10 ** (snr_db / 20))
    return np.clip(audio, -32768, 32767).astype("<i2").tobytes()


def chunks(pcm: bytes, frames: int = 1_600) -> list[bytes]:
    """0.1 s chunks, as the microphone delivers them."""
    size = frames * 2
    return [pcm[i : i + size] for i in range(0, len(pcm), size) if len(pcm[i : i + size]) == size]
