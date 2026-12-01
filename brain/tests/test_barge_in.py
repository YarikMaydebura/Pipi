"""Barge-in: the pure decision, and the mic side (watch while Pipi speaks, then listen on)."""

from __future__ import annotations

import math

import pytest

from pipi_brain.config import LoadedConfig, VadConfig
from pipi_brain.fakes import FakeMicrophone, FakeVad, make_frames
from pipi_brain.speech.audio_gate import AudioGate
from pipi_brain.speech.audio_input import AudioInput
from pipi_brain.speech.barge_in import BargeInDetector, BargeInSettings, decide
from pipi_brain.speech.segmenter import UtteranceSegmenter

FRAME_MS = 32.0
SETTINGS = BargeInSettings(margin_db=10, floor_db=-50, calibrate_ms=300, min_speech_ms=400)
CALIBRATE = math.ceil(300 / FRAME_MS)  # 10 frames
ECHO = (-30.0, True)  # Pipi's own voice in the mic: the VAD calls it speech


def frames(*segments: tuple[tuple[float, bool], int]) -> list[tuple[float, bool]]:
    return [frame for frame, count in segments for _ in range(count)]


# --- the pure decision ---------------------------------------------------------------------------


def test_pipi_echo_alone_never_triggers() -> None:
    assert decide(SETTINGS, frames((ECHO, 200)), frame_ms=FRAME_MS) is None


def test_loud_speech_after_calibration_triggers_after_min_speech_ms() -> None:
    loud = (-15.0, True)  # 15 dB above the echo
    decision = decide(SETTINGS, frames((ECHO, CALIBRATE), (loud, 30)), frame_ms=FRAME_MS)
    assert decision is not None
    assert decision.echo_db == -30.0 and decision.threshold_db == -20.0
    assert decision.level_db == -15.0
    assert decision.speech_started_index == CALIBRATE
    # 13 frames of 32 ms = 416 ms >= 400 ms of loud speech
    assert decision.after_ms == round((CALIBRATE + 13) * FRAME_MS)


def test_speech_less_than_margin_above_the_echo_does_not_trigger() -> None:
    near = (-24.0, True)  # only 6 dB louder than Pipi
    assert decide(SETTINGS, frames((ECHO, CALIBRATE), (near, 100)), frame_ms=FRAME_MS) is None


def test_loud_noise_that_is_not_speech_does_not_trigger() -> None:
    clap = (-5.0, False)
    assert decide(SETTINGS, frames((ECHO, CALIBRATE), (clap, 100)), frame_ms=FRAME_MS) is None


def test_nothing_triggers_while_calibrating_and_loud_calibration_raises_the_bar() -> None:
    loud = (-15.0, True)
    # the participant was already talking when Pipi started: that sets the echo level
    assert decide(SETTINGS, frames((loud, CALIBRATE), (loud, 100)), frame_ms=FRAME_MS) is None


def test_the_floor_keeps_the_bar_up_when_the_echo_is_silent() -> None:
    silent = (-90.0, False)
    soft = (-45.0, True)  # above the silent echo, but under floor + margin (-40)
    assert decide(SETTINGS, frames((silent, CALIBRATE), (soft, 100)), frame_ms=FRAME_MS) is None
    decision = decide(SETTINGS, frames((silent, CALIBRATE), ((-35.0, True), 20)), frame_ms=FRAME_MS)
    assert decision is not None and decision.threshold_db == -40.0


def test_gaps_between_syllables_are_tolerated_but_lone_clicks_never_add_up() -> None:
    loud, gap = (-15.0, True), (-35.0, False)
    syllables = frames((ECHO, CALIBRATE)) + [loud, loud, loud, gap] * 10
    assert decide(SETTINGS, syllables, frame_ms=FRAME_MS) is not None
    clicks = frames((ECHO, CALIBRATE)) + [loud, gap, gap] * 50
    assert decide(SETTINGS, clicks, frame_ms=FRAME_MS) is None


def test_detector_reports_calibration_state() -> None:
    detector = BargeInDetector(SETTINGS, frame_ms=FRAME_MS)
    assert not detector.calibrated
    for _ in range(CALIBRATE):
        detector.push(*ECHO)
    assert detector.calibrated and detector.threshold_db == pytest.approx(-20.0)


# --- AudioInput: watch while Pipi speaks, then listen on ---------------------------------------

# FakeVad: louder than 0.05 = speech. A sine of amplitude a is 20*log10(a/sqrt(2)) dBFS:
# 0.06 ~ -27 dBFS (Pipi's echo), 0.3 ~ -13.5 dBFS (the participant, 13.5 dB louder).
ECHO_AMP, USER_AMP = 0.06, 0.3


@pytest.fixture
def vad_config(dev_config: LoadedConfig) -> VadConfig:
    return dev_config.app.vad


def _audio_input(mic_frames: list, vad_config: VadConfig, gate: AudioGate) -> AudioInput:
    return AudioInput(
        microphone=FakeMicrophone(mic_frames),
        vad=FakeVad(),
        segmenter=UtteranceSegmenter(vad_config, sample_rate=16000, frame_samples=512),
        gate=gate,
        frame_timeout_s=1.0,
    )


async def test_barge_in_keeps_the_participants_first_words_for_the_next_listen(
    vad_config: VadConfig,
) -> None:
    mic = make_frames([(ECHO_AMP, 15), (USER_AMP, 30), (0, 30)])
    user_starts = mic[15].captured_at
    # Pipi spoke until the last frame and the gate's tail would reject everything after it:
    gate = AudioGate(tail_ms=5000, clock=lambda: mic[-1].captured_at)
    audio_input = _audio_input(mic, vad_config, gate)
    with gate.speaking():
        decision = await audio_input.watch_for_barge_in(BargeInDetector(SETTINGS, frame_ms=32))
    assert decision is not None and decision.speech_started_index == 15
    heard: list[bool] = []
    utterance = await audio_input.listen(5.0, on_speech_start=lambda: heard.append(True))
    assert utterance is not None and heard == [True]
    assert utterance.started_at < user_starts  # pre-roll kept: nothing of the first word lost
    assert utterance.duration_ms >= 30 * 32  # the whole sentence, not only what came after


async def test_a_new_line_after_the_barge_in_makes_the_carried_speech_stale(
    vad_config: VadConfig,
) -> None:
    mic = make_frames([(ECHO_AMP, 15), (USER_AMP, 20), (0, 30), (USER_AMP, 20), (0, 30)])
    gate = AudioGate(tail_ms=0, clock=lambda: 0.0)
    audio_input = _audio_input(mic, vad_config, gate)
    vad = audio_input.vad
    assert isinstance(vad, FakeVad)
    with gate.speaking():
        assert await audio_input.watch_for_barge_in(BargeInDetector(SETTINGS, frame_ms=32))
    with gate.speaking():  # Pipi said another line before anybody listened
        pass
    await audio_input.listen(5.0)
    assert vad.resets == 2  # listen started fresh (watch reset once, listen once)


async def test_watching_is_skipped_while_someone_listens(vad_config: VadConfig) -> None:
    audio_input = _audio_input(make_frames([(0, 5)]), vad_config, AudioGate(tail_ms=0))
    audio_input._listening = True  # a listen() is running (e.g. a WoZ line during listening)
    assert await audio_input.watch_for_barge_in(BargeInDetector(SETTINGS, frame_ms=32)) is None


# --- config ------------------------------------------------------------------------------------


def test_config_defaults_and_only_conversational_phases(dev_config: LoadedConfig) -> None:
    barge = dev_config.app.audio.barge_in
    assert barge.enabled and barge.margin_db == 10 and barge.calibrate_ms == 300
    assert barge.min_speech_ms == 400 and set(barge.phases) == {
        "GREETING",
        "FOCUS",
        "CHAT",
        "RETURN",
    }
    with pytest.raises(ValueError, match="not allowed in GAME_MENU"):
        type(barge).model_validate({**barge.model_dump(), "phases": ["CHAT", "GAME_MENU"]})
