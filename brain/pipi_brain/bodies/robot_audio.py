"""Pipi's speech audio in the form the Alpha Mini plays it over RidK.

``rom.actuator.audio.play`` ([AM] p.18) takes "the raw stereo wave audio data" (``data``,
bytes) and its sample ``rate`` (default 44100). Our TTS gives 24 kHz mono 16-bit PCM, so the
samples are resampled (linear interpolation: plenty for speech) and duplicated into two
interleaved channels (L R L R ...). The audio travels inside the WAMP message, so the robot
never has to fetch a URL from the laptop (which eduroam blocks, docs/ROBOT_RIDK.md §2b).

The manual does not say whether ``data`` is bare samples or a whole .wav file: ``robot_pcm``
gives bare samples (what the body sends), ``robot_wav`` the same inside a .wav file (the lab
step ``robot_check --steps audioplay`` tries it if the bare samples are not heard).
"""

from __future__ import annotations

import io
import wave

import numpy as np

from pipi_brain.speech.audio_utils import float_to_pcm16, pcm16_to_float
from pipi_brain.speech.base import SpeechAudio

ROBOT_AUDIO_RATE = 44100  # [AM] p.18: the default `rate` of rom.actuator.audio.play
ROBOT_CHANNELS = 2  # [AM] p.18: "raw stereo wave audio"


def robot_pcm(audio: SpeechAudio, rate: int = ROBOT_AUDIO_RATE) -> bytes:
    """16-bit little-endian stereo samples at ``rate`` (the same sound in both channels)."""
    mono = pcm16_to_float(audio.pcm16)
    if mono.size == 0:
        return b""
    count = max(1, round(mono.size * rate / audio.sample_rate))
    positions = np.arange(count, dtype=np.float64) * (audio.sample_rate / rate)
    resampled = np.interp(positions, np.arange(mono.size), mono).astype(np.float32)
    stereo = np.repeat(resampled, ROBOT_CHANNELS)  # L R L R ...
    return float_to_pcm16(stereo)


def robot_wav(audio: SpeechAudio, rate: int = ROBOT_AUDIO_RATE) -> bytes:
    """``robot_pcm`` inside a .wav file (header + the same samples)."""
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav:
        wav.setnchannels(ROBOT_CHANNELS)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes(robot_pcm(audio, rate))
    return buffer.getvalue()
