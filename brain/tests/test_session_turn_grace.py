"""A phase time limit never drops what the participant just said (Dec 5 feedback).

A teammate's test session: "I talk to him about one thing and all of a sudden he interrupts me
and starts doing another thing". The CHAT/GREETING time limit cut the phase while the
participant was mid-sentence or while Pipi was still answering them. Now that exchange is
finished first (at most ``session.turn_grace_s``), then the phase moves on (``timer_grace``).
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

import pytest

from pipi_brain.config import LoadedConfig
from pipi_brain.dialogue.content import DialogueContent
from pipi_brain.dialogue.llm import ChatMessage
from pipi_brain.fakes import Talking

from .session_harness import Session, make_session, turn

Fixtures = tuple[LoadedConfig, DialogueContent, Path]
OPENER = turn("Hi again! Did you play Valorant this week?")
ANSWER = "Climbing is so cool!"
# A chat the timer ends closes on its own subject (phases/chat.py ``_hand_over``), so the
# script has one more answer after the exchange.
CLOSING = "Hold that thought! First, I have a challenge for you!"
# CHAT ends after 30 s; no silence re-prompt gets in the way of these scripts.
LIMITS = {"session": {"chat_max_s": 30}, "timers": {"silence_reprompt_s": 60}}


@pytest.fixture
def fx(dev_config: LoadedConfig, dialogue_content: DialogueContent, tmp_path: Path) -> Fixtures:
    return dev_config, dialogue_content, tmp_path


def chat_session(fx: Fixtures, script: list[object], **session: object) -> Session:
    return make_session(
        *fx,
        script=script,
        llm=[OPENER, turn(ANSWER), turn(CLOSING)],
        session={**LIMITS["session"], **session},
        timers=LIMITS["timers"],
    )


async def chat_until_game(s: Session) -> None:
    task = s.start()
    assert (await s.woz("goto_phase", phase="CHAT")).ok
    await s.until_phase("GAME_CROCODILE")
    await s.woz("end_session")
    await task


def chat_user_turns(s: Session) -> list[str]:
    return [
        e["data"]["text"]
        for e in s.events("turn")
        if e["phase"] == "CHAT" and e["data"]["speaker"] == "user"
    ]


def left_chat_by_timer(s: Session) -> bool:
    change = next(c for c in s.data("phase_change") if c["from"] == "CHAT")
    return change["to"] == "GAME_CROCODILE" and change["trigger"] == "timer"


async def test_participant_talking_when_time_is_up_is_heard_and_answered(
    fx: Fixtures,
) -> None:
    # Starts talking ~20 s into CHAT, still talking when the 30 s are up.
    s = chat_session(fx, [Talking("I love climbing", after_s=20, lasts_s=15)])
    await chat_until_game(s)
    assert chat_user_turns(s) == ["I love climbing"]
    said = s.pipi_said()
    assert ANSWER in said
    assert said.index(ANSWER) < said.index(CLOSING)  # answer, then move on
    [grace] = s.data("timer_grace")
    assert grace["timer"] == "chat" and grace["outcome"] == "turn_finished"
    assert 0 < grace["waited_s"] < 20
    assert left_chat_by_timer(s)


async def test_pipi_still_answering_when_time_is_up_finishes_the_answer(
    fx: Fixtures,
) -> None:
    # The answer arrives ~27 s into CHAT and the LLM needs 4 s: the 30 s run out meanwhile.
    s = chat_session(fx, [("I love climbing", 23)])
    original = s.chat.complete_json

    async def slow(messages: Sequence[ChatMessage]) -> str:
        await s.clock.sleep(4)
        return await original(messages)

    s.chat.complete_json = slow  # type: ignore[method-assign]
    await chat_until_game(s)
    assert ANSWER in s.pipi_said()
    [grace] = s.data("timer_grace")
    assert grace["outcome"] == "turn_finished"
    assert left_chat_by_timer(s)


async def test_endless_talking_is_cut_after_the_grace_time(fx: Fixtures) -> None:
    s = chat_session(fx, [Talking("and then and then", after_s=20, lasts_s=200)])
    await chat_until_game(s)
    [grace] = s.data("timer_grace")
    assert grace["outcome"] == "grace_over" and grace["waited_s"] == pytest.approx(20, abs=0.2)
    assert chat_user_turns(s) == []  # cut mid-sentence: nothing was heard
    asked = " ".join(m["content"] for call in s.chat.calls for m in call)
    assert "and then and then" not in asked  # and nothing of it reached the LLM
    assert left_chat_by_timer(s)


async def test_silent_participant_moves_on_when_time_is_up(fx: Fixtures) -> None:
    s = chat_session(fx, [])
    await chat_until_game(s)
    assert s.data("timer_grace") == []  # nothing to finish: no waiting
    assert left_chat_by_timer(s)


async def test_no_grace_cuts_at_once_like_before(fx: Fixtures) -> None:
    s = chat_session(fx, [Talking("I love climbing", after_s=20, lasts_s=15)], turn_grace_s=0)
    await chat_until_game(s)
    assert s.data("timer_grace") == []
    assert chat_user_turns(s) == []
    assert left_chat_by_timer(s)
