"""robot_check's lab steps (info, pitch, moves, audioplay) and the robot's audio format.

A fake RidK session answers; a scripted "person" answers the questions. No network, no robot.
"""

from __future__ import annotations

import asyncio
import io
import json
import shutil
import wave
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import pytest

from pipi_brain.bodies.alpha_mini_moves import load_robot_file
from pipi_brain.bodies.robot_audio import robot_pcm, robot_wav
from pipi_brain.speech.base import SpeechAudio
from pipi_brain.tools import robot_check
from pipi_brain.tools.robot_check import COURSE_EXAMPLE_URIS, DOCUMENTED_URIS, run_steps
from pipi_brain.tools.robot_lab import (
    INFO_URIS,
    QUICK_BEHAVIOR_S,
    LabContext,
    lab_sound,
    matching_behaviors,
    play_move,
)

from .conftest import CONFIG_DIR
from .test_robot_check import REALM, FakeComponent, FakeSession

QUICK_S = 0.05


@pytest.fixture(autouse=True)
def no_real_robot(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_args: Any) -> Any:
        raise AssertionError("a test tried to connect to the real RidK router")

    monkeypatch.setattr(robot_check, "autobahn_component", refuse)


class Person:
    """Answers the questions in order; records what was asked."""

    def __init__(self, answers: Iterable[str]) -> None:
        self.answers = list(answers)
        self.asked: list[str] = []

    async def __call__(self, question: str) -> str:
        self.asked.append(question)
        return self.answers.pop(0)


class InfoSession(FakeSession):
    """Answers the info calls with lists like the robot might."""

    async def call(self, uri: str, **kwargs: Any) -> Any:
        await super().call(uri, **kwargs)
        if uri == "rom.optional.behavior.info":
            return {"behaviors": ["BlocklyStand", "BlocklyTaiChiChuan", "BlocklyPushUps"]}
        if uri == "rom.data.info":
            return {"data": {"model": "alpha-mini", "serial": b"\x01"}}
        return None


def lab(person: Person, lines: list[str], **kw: Any) -> LabContext:
    return LabContext(call_timeout_s=1.0, emit=lines.append, ask=person, **kw)


def steps(*names: str) -> list[robot_check.CheckStep]:
    return robot_check.build_steps(list(names))


# --- steps and calls ------------------------------------------------------------------------------


def test_lab_steps_use_only_calls_from_the_examples_or_the_manual() -> None:
    built = steps("info", "pitch", "moves", "audioplay")
    assert [s.name for s in built] == ["info", "pitch", "moves", "audioplay"]
    assert {s.uri for s in built} | set(INFO_URIS) <= COURSE_EXAMPLE_URIS | DOCUMENTED_URIS
    assert not COURSE_EXAMPLE_URIS & DOCUMENTED_URIS  # each call has one source


async def test_info_saves_the_robots_lists_and_points_out_wanted_behaviors() -> None:
    session = InfoSession()
    lines: list[str] = []
    results = await run_steps(
        session, steps("info"), timeout_s=1, emit=lines.append, lab=lab(Person([]), lines)
    )
    assert session.uris() == list(INFO_URIS)
    assert all(r.ok for r in results)
    assert results[0].raw == {"behaviors": ["BlocklyStand", "BlocklyTaiChiChuan", "BlocklyPushUps"]}
    printed = "\n".join(lines)
    assert "BlocklyTaiChiChuan" in printed and "BlocklyPushUps" in printed
    assert "    BlocklyStand" not in printed  # not one of the keywords


def test_behavior_keywords_find_names_anywhere_in_the_answer() -> None:
    info = {"list": [{"name": "BlocklyMoonWalk"}, "BlocklyBow"], "BlocklyKungFu": {}}
    assert matching_behaviors(info) == ["BlocklyMoonWalk", "BlocklyKungFu"]


async def test_pitch_asks_which_sign_is_down_and_returns_to_zero(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("pipi_brain.tools.robot_lab.PITCH_HOLD_S", 0)
    session = FakeSession()
    lines: list[str] = []
    person = Person(["maybe", "y", "n"])  # a bad answer is asked again
    results = await run_steps(
        session, steps("pitch"), timeout_s=1, emit=lines.append, lab=lab(person, lines)
    )
    values = [k["frames"][0]["data"]["body.head.pitch"] for _, k in session.calls]
    assert values == [0.17, -0.17, 0.0]
    assert [r.answer for r in results] == ["y", "n", None, None]
    assert results[-1].value == "+ = DOWN" and len(person.asked) == 3


# --- moves ----------------------------------------------------------------------------------------


def few_moves(*names: str) -> dict[str, Any]:
    library = load_robot_file(CONFIG_DIR / "alpha_mini.yaml").lab_moves
    return {name: library.get(name) for name in names}


async def test_moves_are_played_one_by_one_with_a_verdict_and_end_standing() -> None:
    session = FakeSession()
    lines: list[str] = []
    person = Person(["y", "n"])
    context = lab(person, lines, moves=few_moves("idle", "rps_paper"))
    results = await run_steps(session, steps("moves"), timeout_s=1, emit=lines.append, lab=context)
    verdicts = [(r.name, r.answer) for r in results if r.answer is not None]
    assert verdicts == [("move:idle", "y"), ("move:rps_paper", "n")]
    assert session.uris()[-3:] == [
        "rom.actuator.motor.stop",
        "rom.optional.behavior.stop",
        "rom.optional.behavior.play",
    ]
    assert session.calls[-1][1] == {"name": "BlocklyStand"}
    assert set(session.uris()) <= COURSE_EXAMPLE_URIS | DOCUMENTED_URIS


class SlowBehaviorSession(FakeSession):
    """A behavior takes a little longer than the "did nothing" limit."""

    async def call(self, uri: str, **kwargs: Any) -> Any:
        result = await super().call(uri, **kwargs)
        if uri == "rom.optional.behavior.play":
            await asyncio.sleep(QUICK_BEHAVIOR_S + 0.05)
        return result


async def test_a_behavior_that_ends_at_once_gets_a_warning() -> None:
    (behavior, _rest) = few_moves("nod")["nod"]  # Stand/Gestures/Yes_3, then the rest pose
    quick = await play_move(FakeSession(), "nod", (behavior,), 1.0)
    assert quick.ok and "Stand/Gestures/Yes_3" in (quick.warning or "")
    assert "unknown name or robot stuck" in (quick.warning or "")
    played = await play_move(SlowBehaviorSession(), "nod", (behavior,), 1.0)
    assert played.ok and played.warning is None


async def test_quit_skips_the_remaining_moves_but_still_stands_up() -> None:
    session = FakeSession()
    lines: list[str] = []
    context = lab(Person(["q"]), lines, moves=few_moves("rps_paper", "rps_rock"))
    results = await run_steps(session, steps("moves"), timeout_s=1, emit=lines.append, lab=context)
    assert [r.name for r in results] == ["move:rps_paper", "stop_motor", "stop_behav", "stand"]
    assert results[0].answer == "quit"


async def test_ctrl_c_during_a_move_stops_the_robot_and_stands_it_up() -> None:
    session = FakeSession(hang={"rom.actuator.motor.write"})
    interrupt = asyncio.Event()
    lines: list[str] = []
    context = lab(Person([]), lines, moves=few_moves("rps_paper", "rps_rock"), interrupt=interrupt)
    running = asyncio.ensure_future(
        run_steps(session, steps("moves"), timeout_s=1, emit=lines.append, lab=context)
    )
    await asyncio.sleep(QUICK_S)
    interrupt.set()  # what the Ctrl+C handler does
    results = await asyncio.wait_for(running, 2)
    assert results[0].error == "interrupted (Ctrl+C)"
    assert [r.name for r in results[1:]] == ["stop_motor", "stop_behav", "stand"]
    assert session.uris().count("rom.actuator.motor.write") == 1  # rps_rock never started


# --- audioplay ------------------------------------------------------------------------------------


async def test_audioplay_sends_the_sound_and_tries_a_wav_file_if_not_heard() -> None:
    session = FakeSession()
    lines: list[str] = []
    results = await run_steps(
        session,
        steps("audioplay"),
        timeout_s=1,
        emit=lines.append,
        lab=lab(Person(["n", "y"]), lines),
    )
    assert [(r.name, r.answer) for r in results] == [("audioplay", "n"), ("audio_wav", "y")]
    (_, raw), (_, wav_file) = session.calls
    assert raw["rate"] == 44100 and raw["sync"] is True
    assert len(raw["data"]) == round(lab_sound().duration_s * 44100) * 4
    assert wav_file["data"][:4] == b"RIFF"


async def test_audioplay_stops_after_the_first_heard_sound() -> None:
    session = FakeSession()
    lines: list[str] = []
    results = await run_steps(
        session, steps("audioplay"), timeout_s=1, emit=lines.append, lab=lab(Person(["y"]), lines)
    )
    assert [r.answer for r in results] == ["y"] and len(session.calls) == 1


def test_robot_audio_is_44k_stereo_with_both_channels_equal() -> None:
    audio = SpeechAudio(pcm16=(b"\x00\x10" + b"\x00\xf0") * 12000, sample_rate=24000)  # 1 s
    data = robot_pcm(audio)
    assert len(data) == 44100 * 2 * 2
    samples = memoryview(data).cast("h")
    assert all(samples[i] == samples[i + 1] for i in range(0, 2000, 2))
    with wave.open(io.BytesIO(robot_wav(audio))) as wav:
        assert (wav.getnchannels(), wav.getframerate(), wav.getnframes()) == (2, 44100, 44100)
    assert robot_pcm(SpeechAudio(pcm16=b"", sample_rate=24000)) == b""


# --- the command line -----------------------------------------------------------------------------


@pytest.fixture
def lab_config(tmp_config_dir: Path, no_env_secrets: None, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("RIDK_REALM", REALM)
    shutil.copy(CONFIG_DIR / "alpha_mini.yaml", tmp_config_dir / "alpha_mini.yaml")
    config = tmp_config_dir / "dev.yaml"
    config.write_text("extends: base.yaml\nmode: dev\nlogging:\n  dir: lab_logs\n", "utf-8")
    return config


def test_main_moves_records_the_verdicts_in_the_report(
    lab_config: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    session = InfoSession()
    monkeypatch.setattr(robot_check, "autobahn_component", FakeComponent(session).factory)
    monkeypatch.setattr(robot_check.LabContext, "__init__", _lab_init_with(Person(["y", "n"])))

    code = robot_check.main(
        ["--config", str(lab_config), "--steps", "connect,info,moves", "--moves", "idle,nod"]
    )

    out = capsys.readouterr().out
    assert code == 0 and "Watcher's answers: y: move:idle; n: move:nod" in out
    (report,) = (lab_config.parent / "lab_logs").glob("ROBOTCHECK_*.json")
    text = report.read_text("utf-8")
    saved = json.loads(text)
    answers = {s["name"]: s["answer"] for s in saved["steps"] if s["answer"]}
    assert answers == {"move:idle": "y", "move:nod": "n"}
    assert saved["steps"][0]["raw"]["behaviors"][1] == "BlocklyTaiChiChuan"
    assert REALM not in text + out
    # the fake robot answers at once: the behavior in nod gets the "did nothing" warning
    warned = {s["name"]: s["warning"] for s in saved["steps"] if s["warning"]}
    assert list(warned) == ["move:nod"] and "Stand/Gestures/Yes_3" in warned["move:nod"]
    assert "WARNING nod: behavior ended at once" in out
    # the moves step ends standing, then the arms glide to the measured rest pose
    assert [s["name"] for s in saved["steps"]][-2:] == ["stand", "rest"]
    uri, kwargs = session.calls[-1]
    assert uri == "rom.actuator.motor.write"
    assert kwargs["frames"][0]["data"]["body.arms.right.lower.roll"] == -0.873


def _lab_init_with(person: Person) -> Any:
    original = LabContext.__init__

    def init(self: LabContext, *args: Any, **kwargs: Any) -> None:
        original(self, *args, **kwargs)
        self.ask = person
        self.interrupt = asyncio.Event()  # no Ctrl+C handler inside the test runner

    return init


def test_main_refuses_an_unknown_lab_move(
    lab_config: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert (
        robot_check.main(["--config", str(lab_config), "--steps", "moves", "--moves", "fly"]) == 2
    )
    assert "not in lab_moves: fly" in capsys.readouterr().err
