"""The computer's own voice for the offline session (macOS ``say`` / Windows SAPI).

No real program runs here: a fake runner writes the WAV file the voice program would write.
"""

from __future__ import annotations

import shutil
import sys
import wave
from pathlib import Path

import pytest

from pipi_brain.config import OfflineVoiceConfig
from pipi_brain.speech.system_voice import (
    SAMPLE_RATE,
    SystemVoice,
    VoiceCommand,
    system_voice_command,
)

SETTINGS = OfflineVoiceConfig(macos_voice="Samantha", rate_wpm=185, timeout_s=2)


def write_wav(path: Path, frames: bytes, rate: int = SAMPLE_RATE, width: int = 2) -> None:
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(width)
        out.setframerate(rate)
        out.writeframes(frames)


class FakeRunner:
    """Pretends to be ``say``: writes ``frames`` into the output file the command names."""

    def __init__(self, frames: bytes = b"\x01\x00" * 2400, *, fail: bool = False) -> None:
        self.frames, self.fail = frames, fail
        self.commands: list[VoiceCommand] = []

    async def __call__(self, command: VoiceCommand, timeout_s: float) -> None:
        self.commands.append(command)
        if self.fail:
            raise RuntimeError("voice program crashed")
        write_wav(command.out_path, self.frames)


# --- which program, with which arguments ---------------------------------------------------


def test_macos_uses_say_with_the_text_in_a_file(tmp_path: Path) -> None:
    command = system_voice_command("darwin", SETTINGS, tmp_path, "-rf / is not an option")

    assert command is not None
    argv = command.argv
    assert argv[0] == "say" and argv[argv.index("-v") + 1] == "Samantha"
    assert argv[argv.index("-r") + 1] == "185"
    assert "--data-format=LEI16@24000" in argv and "--file-format=WAVE" in argv
    # the text never becomes an argument (so it cannot be read as an option)
    assert "-rf / is not an option" not in argv
    text_file = Path(argv[argv.index("-f") + 1])
    assert text_file.read_text(encoding="utf-8") == "-rf / is not an option"
    assert Path(argv[argv.index("-o") + 1]) == command.out_path


def test_windows_uses_sapi_with_the_text_in_an_environment_variable(tmp_path: Path) -> None:
    text = 'It\'s "quoted"; $(evil) `too`'
    command = system_voice_command("win32", SETTINGS, tmp_path, text)

    assert command is not None
    assert command.argv[0].lower().startswith("powershell")
    script = command.argv[-1]
    assert "System.Speech" in script and text not in script
    assert command.env["PIPI_TTS_TEXT"] == text
    assert command.env["PIPI_TTS_OUT"] == str(command.out_path)


def test_other_systems_have_no_system_voice(tmp_path: Path) -> None:
    assert system_voice_command("linux", SETTINGS, tmp_path, "hi") is None


# --- speaking ---------------------------------------------------------------------------------


async def test_the_wav_from_the_voice_program_becomes_the_speech_audio() -> None:
    runner = FakeRunner(frames=b"\x10\x00" * 4800)  # 0.2 s at 24 kHz
    voice = SystemVoice(SETTINGS, platform="darwin", runner=runner)

    audio = await voice.synthesize("Okay, time to read.")

    assert audio.sample_rate == SAMPLE_RATE and audio.pcm16 == b"\x10\x00" * 4800
    assert voice.fallbacks == 0 and voice.name == "system voice (Samantha)"
    assert not runner.commands[0].out_path.exists()  # temporary files are cleaned up


async def test_a_failing_voice_program_falls_back_to_babble() -> None:
    voice = SystemVoice(SETTINGS, platform="darwin", runner=FakeRunner(fail=True))

    audio = await voice.synthesize("Let's play Crocodile!")

    assert audio.duration_s > 0.5  # babble: the body still "talks"
    assert voice.fallbacks == 1


async def test_a_wrong_wav_format_falls_back_to_babble(tmp_path: Path) -> None:
    class EightBit(FakeRunner):
        async def __call__(self, command: VoiceCommand, timeout_s: float) -> None:
            write_wav(command.out_path, b"\x80" * 2400, width=1)

    voice = SystemVoice(SETTINGS, platform="darwin", runner=EightBit())

    assert (await voice.synthesize("hello")).duration_s > 0.5
    assert voice.fallbacks == 1


async def test_without_a_system_voice_it_is_babble_from_the_start() -> None:
    runner = FakeRunner()
    voice = SystemVoice(SETTINGS, platform="linux", runner=runner)

    assert (await voice.synthesize("hello there")).duration_s > 0.5
    assert runner.commands == [] and voice.name == "synthetic babble"


async def test_switched_off_in_the_config_means_babble() -> None:
    runner = FakeRunner()
    off = SETTINGS.model_copy(update={"system": False})
    voice = SystemVoice(off, platform="darwin", runner=runner)

    await voice.synthesize("hello")
    assert runner.commands == [] and voice.name == "synthetic babble"


async def test_warm_up_reports_whether_the_system_voice_works() -> None:
    good = SystemVoice(SETTINGS, platform="darwin", runner=FakeRunner())
    bad = SystemVoice(SETTINGS, platform="darwin", runner=FakeRunner(fail=True))

    assert await good.warm_up() == "system voice (Samantha)"
    assert "babble" in await bad.warm_up()


@pytest.mark.skipif(
    sys.platform != "darwin" or shutil.which("say") is None, reason="needs macOS say"
)
async def test_the_real_macos_voice_speaks() -> None:
    voice = SystemVoice(SETTINGS.model_copy(update={"timeout_s": 20}), platform="darwin")

    audio = await voice.synthesize("Hi, I am Pipi.")

    assert voice.fallbacks == 0 and audio.duration_s > 0.4
