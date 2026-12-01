"""Stopping Pipi mid-line: barge-in (talking over Pipi), the WoZ "Stop talking", a click on Pipi."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from pipi_brain.config import LoadedConfig
from pipi_brain.dialogue.content import DialogueContent
from pipi_brain.fakes import FakeBargeInListener, FakeBody
from pipi_brain.phases.conversation import reply
from pipi_brain.phases.terminal_commands import parse_terminal_command
from pipi_brain.phases.voice import SayMeta
from pipi_brain.protocol import WozCommand
from pipi_brain.speech.barge_in import BargeInDecision

from .session_harness import Session, make_session, turn
from .test_voice_parts import run

REPLY = "Nice to meet you, Lena! What do you do for fun?"
FIRST = "Nice to meet you, Lena!"
DECISION = BargeInDecision(
    after_ms=800, echo_db=-31.0, threshold_db=-21.0, level_db=-14.5, speech_started_index=12
)


def session(
    loaded: LoadedConfig,
    content: DialogueContent,
    tmp_path: Path,
    *,
    phase: str = "CHAT",
    barge: list[object] | None = None,
    pet: FakeBody | None = None,
    **kw: Any,
) -> Session:
    pet = pet or FakeBody(name="desktop_pet", talk_until_stopped=True)
    robot = FakeBody(name="fake_robot")
    s = make_session(
        loaded, content, tmp_path, bodies={"desktop_pet": pet, "fake_robot": robot}, **kw
    )
    s.pet = pet
    s.ctl.state.phase = phase  # type: ignore[assignment]
    s.ctl.bodies._active = "desktop_pet"  # Pipi is on the screen
    if barge is not None:
        s.ctl.voice._listener = FakeBargeInListener(list(barge), clock=s.clock)
    return s


def spoken_parts(s: Session) -> list[object]:
    return [arg for name, arg in s.pet.calls if name == "speak"]


async def say_reply(s: Session, **kw: Any) -> None:
    await run(s, s.ctl.voice.say(REPLY, SayMeta(), split=True, interruptible=True, **kw))


# --- barge-in --------------------------------------------------------------------------------


async def test_talking_over_a_live_reply_stops_pipi_and_drops_the_rest(
    dev_config: LoadedConfig, dialogue_content: DialogueContent, tmp_path: Path
) -> None:
    s = session(dev_config, dialogue_content, tmp_path, barge=[DECISION])
    await say_reply(s)
    assert spoken_parts(s) == [FIRST]  # the second sentence was never sent
    assert ("stop", None) in s.pet.calls
    (event,) = s.data("barge_in")
    assert event == {
        "source": "barge_in",
        "after_ms": 800,
        "parts": 2,
        "parts_sent": 1,
        "parts_dropped": 1,
        "echo_db": -31.0,
        "threshold_db": -21.0,
        "level_db": -14.5,
        "stopped": "desktop_pet",
    }
    assert s.events("barge_in")[0]["phase"] == "CHAT"
    assert not s.ctl.voice.speaking


async def test_the_llm_reply_in_chat_can_be_talked_over(
    dev_config: LoadedConfig, dialogue_content: DialogueContent, tmp_path: Path
) -> None:
    s = session(dev_config, dialogue_content, tmp_path, barge=[DECISION], llm=[turn(REPLY)])
    await run(s, reply(s.ctl.ctx, "hi"))
    assert len(s.data("barge_in")) == 1 and spoken_parts(s) == [FIRST]


async def test_no_barge_in_in_games_or_for_fixed_lines(
    dev_config: LoadedConfig, dialogue_content: DialogueContent, tmp_path: Path
) -> None:
    pet = FakeBody(name="desktop_pet")  # finishes every line by itself
    s = session(
        dev_config, dialogue_content, tmp_path, phase="GAME_MENU", barge=[DECISION], pet=pet
    )
    await say_reply(s)  # a game phase: never watched
    s.ctl.state.phase = "CHAT"
    await run(s, s.ctl.ctx.say_line("silence_reprompt"))  # a fixed line: never watched
    listener = s.ctl.voice._listener
    assert isinstance(listener, FakeBargeInListener) and listener.watched == 0
    assert s.data("barge_in") == [] and len(spoken_parts(s)) == 3


async def test_barge_in_can_be_switched_off(
    dev_config: LoadedConfig, dialogue_content: DialogueContent, tmp_path: Path
) -> None:
    pet = FakeBody(name="desktop_pet")
    off = dev_config.app.audio.barge_in.model_copy(update={"enabled": False})
    s = session(
        dev_config, dialogue_content, tmp_path, barge=[DECISION], pet=pet, audio={"barge_in": off}
    )
    await say_reply(s)
    assert s.data("barge_in") == [] and spoken_parts(s) == [FIRST, REPLY[len(FIRST) + 1 :]]


async def test_a_body_that_cannot_stop_only_drops_the_next_sentences(
    dev_config: LoadedConfig, dialogue_content: DialogueContent, tmp_path: Path
) -> None:
    pet = FakeBody(name="desktop_pet", talk_until_stopped=True, can_stop_speech=False)
    s = session(dev_config, dialogue_content, tmp_path, barge=[DECISION], pet=pet)
    await say_reply(s)
    assert ("stop", None) not in s.pet.calls and spoken_parts(s) == [FIRST]
    (unsupported,) = s.data("barge_in_unsupported")
    assert unsupported["body"] == "desktop_pet" and unsupported["parts_dropped"] == 1
    assert s.data("barge_in")[0]["stopped"] is None


async def test_a_mic_that_cannot_watch_just_lets_pipi_finish(
    dev_config: LoadedConfig, dialogue_content: DialogueContent, tmp_path: Path
) -> None:
    pet = FakeBody(name="desktop_pet")
    s = session(
        dev_config,
        dialogue_content,
        tmp_path,
        barge=["busy", RuntimeError("mic gone")],
        pet=pet,
    )
    await say_reply(s)
    await say_reply(s)
    assert len(spoken_parts(s)) == 4 and s.data("barge_in") == []
    (error,) = s.data("audio_error")
    assert error["fallback"] == "no_barge_in"


# --- hush: WoZ "Stop talking", /hush, click on Pipi --------------------------------------------


async def hush_while_speaking(s: Session, hush: Any) -> Any:
    """Start a reply, wait until its first sentence plays, then call ``hush()``."""
    speaking = asyncio.ensure_future(say_reply(s))
    for _ in range(10_000):
        if s.ctl.voice.speaking:
            break
        await asyncio.sleep(0)
    result = hush()
    if asyncio.iscoroutine(result):
        result = await result
    await speaking
    return result


async def test_woz_stop_talking_silences_pipi_without_changing_the_phase(
    dev_config: LoadedConfig, dialogue_content: DialogueContent, tmp_path: Path
) -> None:
    s = session(dev_config, dialogue_content, tmp_path)
    outcome = await hush_while_speaking(s, lambda: s.woz("hush", reason="participant_request"))
    assert outcome.ok and s.ctl.state.phase == "CHAT"
    assert ("stop", None) in s.pet.calls and spoken_parts(s) == [FIRST]
    (event,) = s.data("hush")
    assert event["source"] == "woz" and event["parts_dropped"] == 1
    assert event["stopped"] == "desktop_pet" and event["after_ms"] is not None
    (action,) = s.data("woz_action")
    assert action["command"] == "hush" and action["reason"] == "participant_request"


async def test_woz_stop_talking_when_pipi_is_quiet_is_refused(
    dev_config: LoadedConfig, dialogue_content: DialogueContent, tmp_path: Path
) -> None:
    s = session(dev_config, dialogue_content, tmp_path)
    outcome = await s.woz("hush")
    assert not outcome.ok and outcome.error == "Pipi is not talking right now"
    assert s.data("hush") == []


def test_terminal_hush_is_the_same_woz_command() -> None:
    parsed = parse_terminal_command("/hush")
    assert isinstance(parsed, WozCommand) and parsed.command == "hush"


async def test_clicking_pipi_while_it_speaks_stops_it(
    dev_config: LoadedConfig, dialogue_content: DialogueContent, tmp_path: Path
) -> None:
    s = session(dev_config, dialogue_content, tmp_path)
    s.ctl.bodies.subscribe_pet_clicks(s.ctl._on_pet_click)
    await hush_while_speaking(s, lambda: s.pet.click("pipi"))
    (event,) = s.data("hush")
    assert event["source"] == "click" and spoken_parts(s) == [FIRST]


async def test_clicks_change_nothing_when_quiet_in_games_or_on_other_targets(
    dev_config: LoadedConfig, dialogue_content: DialogueContent, tmp_path: Path
) -> None:
    pet = FakeBody(name="desktop_pet")
    s = session(dev_config, dialogue_content, tmp_path, pet=pet)
    s.ctl.bodies.subscribe_pet_clicks(s.ctl._on_pet_click)
    s.pet.click("pipi")  # nobody is speaking
    s.pet.click("persona:calm")
    s.ctl.state.phase = "GAME_MENU"
    pet.talk_until_stopped = True
    speaking = asyncio.ensure_future(say_reply(s))
    for _ in range(1000):
        await asyncio.sleep(0)
    s.pet.click("pipi")  # a game line: clicks do not stop it
    assert not speaking.done()
    s.ctl.voice.hush("woz")  # the experimenter still can
    await speaking
    assert [d["source"] for d in s.data("hush")] == ["woz"]
