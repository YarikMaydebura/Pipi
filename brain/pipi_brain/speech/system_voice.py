"""The computer's own voice, for the offline session (no API key): real words, no network.

macOS: the built-in ``say`` program. Windows: the built-in SAPI voice (System.Speech) through
PowerShell. Both write a 16-bit mono 24 kHz WAV file (the same format as gpt-4o-mini-tts), so
the rest of the system is unchanged: the pet's mouth follows the loudness, the fake robot plays
the same audio. Both run locally.

The text never becomes a command-line argument: ``say`` reads it from a file, PowerShell from an
environment variable, so no text can be read as an option or as code.

If the voice program is missing, fails or is too slow, that line uses the synthetic babble
voice instead (``fallbacks`` counts it, and a warning is printed once). Real sessions never use
this: they speak with ``models.tts``.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import shutil
import sys
import tempfile
import wave
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from pipi_brain.config import OfflineVoiceConfig
from pipi_brain.resilience import describe_error, with_timeout
from pipi_brain.speech.base import SpeechAudio
from pipi_brain.tools.babble import babble

SAMPLE_RATE = 24000
SAMPLE_WIDTH = 2  # bytes: 16-bit PCM
BABBLE_NAME = "synthetic babble"
WARM_UP_TEXT = "Hi!"
WARM_UP_TIMEOUT_S = 20.0  # the very first `say` loads the voice (about 4 s on a MacBook)
SAPI_NORMAL_WPM = 180  # Windows SAPI rate 0 is roughly this many words per minute
SAPI_WPM_PER_STEP = 20

# PowerShell script for Windows. Text, voice and output path come from environment variables.
SAPI_SCRIPT = (
    "Add-Type -AssemblyName System.Speech; "
    "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
    "if ($env:PIPI_TTS_VOICE) { $s.SelectVoice($env:PIPI_TTS_VOICE) }; "
    "$s.Rate = [int]$env:PIPI_TTS_RATE; "
    "$f = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo("
    "24000, [System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen, "
    "[System.Speech.AudioFormat.AudioChannel]::Mono); "
    "$s.SetOutputToWaveFile($env:PIPI_TTS_OUT, $f); "
    "$s.Speak($env:PIPI_TTS_TEXT); $s.Dispose()"
)


class SystemVoiceError(Exception):
    """The voice program failed or wrote something we cannot play."""


@dataclass(frozen=True)
class VoiceCommand:
    argv: list[str]
    out_path: Path
    env: Mapping[str, str] = field(default_factory=dict)  # added to the normal environment


Runner = Callable[[VoiceCommand, float], Awaitable[None]]


def system_voice_command(
    platform: str, settings: OfflineVoiceConfig, workdir: Path, text: str
) -> VoiceCommand | None:
    """The program that speaks ``text`` into a WAV file in ``workdir``; None = no system voice."""
    out_path = workdir / "line.wav"
    if platform == "darwin":
        text_file = workdir / "line.txt"
        text_file.write_text(text, encoding="utf-8")
        argv = ["say", "-o", str(out_path), "--file-format=WAVE"]
        argv.append(f"--data-format=LEI16@{SAMPLE_RATE}")
        if settings.macos_voice:
            argv += ["-v", settings.macos_voice]
        argv += ["-r", str(settings.rate_wpm), "-f", str(text_file)]
        return VoiceCommand(argv, out_path)
    if platform == "win32":
        steps = round((settings.rate_wpm - SAPI_NORMAL_WPM) / SAPI_WPM_PER_STEP)
        env = {
            "PIPI_TTS_TEXT": text,
            "PIPI_TTS_OUT": str(out_path),
            "PIPI_TTS_VOICE": settings.windows_voice or "",
            "PIPI_TTS_RATE": str(max(-10, min(10, steps))),
        }
        argv = ["powershell", "-NoProfile", "-NonInteractive", "-Command", SAPI_SCRIPT]
        return VoiceCommand(argv, out_path, env)
    return None


async def run_voice_program(command: VoiceCommand, timeout_s: float) -> None:
    """Run the voice program; raises on a non-zero exit or after ``timeout_s`` (then kills it)."""
    process = await asyncio.create_subprocess_exec(
        *command.argv,
        env={**os.environ, **command.env},
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        _, stderr = await with_timeout(process.communicate(), timeout_s)
    except BaseException:  # timeout or cancelled: never leave the program running
        with contextlib.suppress(ProcessLookupError):
            process.kill()
        raise
    if process.returncode != 0:
        detail = stderr.decode(errors="replace").strip()[:200]
        raise SystemVoiceError(f"{command.argv[0]} exited with {process.returncode}: {detail}")


def read_speech_wav(path: Path) -> SpeechAudio:
    with wave.open(str(path), "rb") as wav:
        if wav.getnchannels() != 1 or wav.getsampwidth() != SAMPLE_WIDTH:
            raise SystemVoiceError(
                f"unexpected WAV: {wav.getnchannels()} channel(s), {wav.getsampwidth()} bytes"
            )
        frames = wav.readframes(wav.getnframes())
        rate = wav.getframerate()
    if not frames:
        raise SystemVoiceError("the voice program wrote no audio")
    return SpeechAudio(pcm16=frames, sample_rate=rate)


class SystemVoice:
    """TextToSpeech with the computer's own voice; babble for any line it cannot speak."""

    def __init__(
        self,
        settings: OfflineVoiceConfig,
        *,
        platform: str = sys.platform,
        runner: Runner = run_voice_program,
    ) -> None:
        self._settings = settings
        self._platform = platform
        self._runner = runner
        self._available = settings.system and _has_program(platform, runner)
        self.fallbacks = 0
        self.last_error: str | None = None

    @property
    def name(self) -> str:
        if not self._available:
            return BABBLE_NAME
        voice = self._settings.macos_voice if self._platform == "darwin" else None
        voice = voice or (self._settings.windows_voice if self._platform == "win32" else None)
        return f"system voice ({voice or 'default'})"

    async def synthesize(self, text: str) -> SpeechAudio:
        return await self._speak(text, self._settings.timeout_s)

    async def warm_up(self) -> str:
        """Speak one short line (loads the voice); returns the health text for the log."""
        if not self._available:
            return BABBLE_NAME
        before = self.fallbacks
        await self._speak(WARM_UP_TEXT, max(WARM_UP_TIMEOUT_S, self._settings.timeout_s))
        if self.fallbacks > before:
            return f"{BABBLE_NAME} (system voice failed: {self.last_error})"
        return self.name

    async def _speak(self, text: str, timeout_s: float) -> SpeechAudio:
        if not self._available:
            return babble(text)
        try:
            with tempfile.TemporaryDirectory(prefix="pipi-voice-") as workdir:
                command = system_voice_command(self._platform, self._settings, Path(workdir), text)
                if command is None:
                    raise SystemVoiceError(f"no system voice on {self._platform}")
                await self._runner(command, timeout_s)
                return read_speech_wav(command.out_path)
        except (OSError, TimeoutError, SystemVoiceError, wave.Error, RuntimeError) as exc:
            return self._fall_back(text, exc)

    def _fall_back(self, text: str, exc: BaseException) -> SpeechAudio:
        self.fallbacks += 1
        self.last_error = describe_error(exc)
        if self.fallbacks == 1:
            print(
                f"[offline voice] system voice failed ({self.last_error}); using babble",
                file=sys.stderr,
            )
        return babble(text)


def _has_program(platform: str, runner: Runner) -> bool:
    if runner is not run_voice_program:  # a test runner pretends the program exists
        return platform in ("darwin", "win32")
    if platform == "darwin":
        return shutil.which("say") is not None
    if platform == "win32":
        return shutil.which("powershell") is not None
    return False
