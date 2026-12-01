"""CHAT -> games: "let's play!" gets the real choice at once (Nov 29 session feedback).

In the real session the participant said "Let's play games" during CHAT and the chat LLM
improvised a game with wrong rules. Now the wish is recognised (keywords, then a small LLM
check for weaker words) and Pipi answers with the games it really offers, or starts the game
the participant named. These sessions offer what the robot offers (games.yaml: Crocodile and
the staring contest; no duel, no rock-paper-scissors).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from pipi_brain.config import LoadedConfig
from pipi_brain.dialogue.content import DialogueContent

from .session_harness import Session, make_session, turn

Fixtures = tuple[LoadedConfig, DialogueContent, Path]
ROBOT_GAMES = ("crocodile_robot", "staring")
OFFER = "Okay! We can play Crocodile or a staring contest. Which one?"
OPENER = turn("Hi again! Did you play Valorant this week?")


@pytest.fixture
def fx(dev_config: LoadedConfig, dialogue_content: DialogueContent, tmp_path: Path) -> Fixtures:
    return dev_config, dialogue_content, tmp_path


def intent(action: str, game: str | None = None) -> str:
    return json.dumps({"action": action, "game": game})


def play_check(wants: bool, game: str | None = None) -> str:
    return json.dumps({"wants_game": wants, "game": game})


def robot_session(fx: Fixtures, **kw: Any) -> Session:
    return make_session(*fx, offered=ROBOT_GAMES, session={"default_game": "staring"}, **kw)


async def chat_until(s: Session, phase: str) -> None:
    """Jump into CHAT with the WoZ, end the session once ``phase`` starts."""
    task = s.start()
    assert (await s.woz("goto_phase", phase="CHAT")).ok
    await s.until_phase(phase)
    await s.woz("end_session")
    await task


def purposes(s: Session) -> list[str]:
    """What each LLM call was for (by its system prompt)."""
    found = []
    for call in s.chat.calls:
        system = call[0]["content"]
        if "Current phase: CHAT" in system:
            found.append("chat")
        elif "asks to play a game" in system:
            found.append("play_check")
        elif "What do you want to play next?" in system:
            found.append("game_intent")
        else:
            found.append("other")
    return found


async def test_lets_play_gets_the_real_choice_then_the_chosen_game(fx: Fixtures) -> None:
    s = robot_session(
        fx,
        script=["Let's play games!", "crocodile"],
        llm=[OPENER, intent("start_game", "crocodile_robot")],
    )
    await chat_until(s, "GAME_CROCODILE")
    assert s.phases()[:3] == ["MIGRATE_OUT", "CHAT", "GAME_CROCODILE"]
    said = s.pipi_said()
    assert OFFER in said and "Okay, Crocodile it is!" in said
    assert "chat_transition" not in s.pipi_lines()  # no "I have a challenge for you"
    assert purposes(s)[:2] == ["chat", "game_intent"]  # no chat reply to "let's play"
    assert s.data("game_choice") == [
        {
            "heard": "Let's play games!",
            "game": None,
            "method": "keyword",
            "action": "play",
            "context": "chat",
        },
        {"heard": "crocodile", "game": "crocodile_robot", "method": "llm", "context": "chat"},
    ]
    change = next(c for c in s.data("phase_change") if c["to"] == "GAME_CROCODILE")
    assert change["trigger"] == "auto"


async def test_naming_a_game_starts_it_at_once(fx: Fixtures) -> None:
    s = robot_session(fx, script=["Can we play the staring contest?"], llm=[OPENER])
    await chat_until(s, "GAME_CHOSEN")
    assert s.phases()[:3] == ["MIGRATE_OUT", "CHAT", "GAME_CHOSEN"]
    assert "Okay, a staring contest it is!" in s.pipi_said()
    assert OFFER not in s.pipi_said()
    assert s.data("game_choice") == [
        {
            "heard": "Can we play the staring contest?",
            "game": "staring",
            "method": "keyword",
            "context": "chat",
        }
    ]
    assert s.data("game_start")[0]["game"] == "staring"
    assert purposes(s) == ["chat"]  # only the opener: no LLM needed for the choice


async def test_lets_play_crocodile_with_a_curly_apostrophe(fx: Fixtures) -> None:
    s = robot_session(fx, script=["Let’s play crocodile"], llm=[OPENER])
    await chat_until(s, "GAME_CROCODILE")
    assert "Okay, Crocodile it is!" in s.pipi_said()
    assert s.data("game_choice")[0]["game"] == "crocodile_robot"


async def test_a_game_the_robot_does_not_offer_gets_the_real_list(fx: Fixtures) -> None:
    s = robot_session(
        fx,
        script=["let's play rock paper scissors", "the staring one"],
        llm=[OPENER, intent("start_game", "staring")],
    )
    await chat_until(s, "GAME_CHOSEN")
    assert "I can't play that one yet. How about Crocodile or a staring contest?" in s.pipi_said()
    first, second = s.data("game_choice")
    assert first == {
        "heard": "let's play rock paper scissors",
        "game": "rps_arms",
        "method": "keyword",
        "action": "play",
        "available": False,
        "context": "chat",
    }
    assert (second["game"], second["context"]) == ("staring", "chat")


async def test_talking_about_games_is_just_chat(fx: Fixtures) -> None:
    """A weaker word ("games") gets one LLM check; "no" -> the chat goes on as before."""
    s = robot_session(
        fx,
        script=["I play a lot of games", None, None],
        llm=[OPENER, play_check(False), turn("Cool! Which one is your favourite?")],
    )
    await chat_until(s, "GAME_CROCODILE")
    assert purposes(s)[:3] == ["chat", "play_check", "chat"]
    assert "Cool! Which one is your favourite?" in s.pipi_said()
    assert "chat_transition" in s.pipi_lines() and OFFER not in s.pipi_said()
    assert s.data("game_choice") == []


async def test_the_llm_check_recognises_a_softer_wish(fx: Fixtures) -> None:
    s = robot_session(
        fx,
        script=["a game would be fun now", "crocodile"],
        llm=[OPENER, play_check(True), intent("start_game", "crocodile_robot")],
    )
    await chat_until(s, "GAME_CROCODILE")
    assert OFFER in s.pipi_said()
    assert s.data("game_choice")[0]["method"] == "llm"
    playable = s.chat.calls[1][0]["content"].split("Return ONLY")[0]
    assert "crocodile_robot" in playable and "quick_draw" not in playable  # only offered games


async def test_a_failed_llm_check_keeps_chatting(fx: Fixtures) -> None:
    s = robot_session(
        fx,
        script=["games are my thing", None, None],
        llm=[OPENER, RuntimeError("no network"), turn("Nice, tell me more!")],
    )
    await chat_until(s, "GAME_CROCODILE")
    assert "Nice, tell me more!" in s.pipi_said() and OFFER not in s.pipi_said()
    assert s.data("llm_error")[0]["purpose"] == "play_intent"


async def test_silence_after_the_offer_picks_the_default_game(fx: Fixtures) -> None:
    s = robot_session(fx, script=["let's play"], llm=[OPENER])
    await chat_until(s, "GAME_CHOSEN")
    assert "Let's do a staring contest then!" in s.pipi_said()
    assert s.data("game_choice")[-1] == {
        "heard": None,
        "game": "staring",
        "method": "default",
        "context": "chat",
    }


async def test_the_menu_names_only_the_offered_games(fx: Fixtures) -> None:
    s = robot_session(fx, script=["crocodile"], llm=[intent("start_game", "crocodile_robot")])
    task = s.start()
    assert (await s.woz("goto_phase", phase="GAME_MENU")).ok
    await s.until_phase("GAME_CHOSEN")
    await s.woz("end_session")
    await task
    assert "What do you want to play next: Crocodile or a staring contest?" in s.pipi_said()
    prompt = s.chat.calls[0][0]["content"]
    games_now = prompt.split("Games Pipi knows but cannot play right now")[0]
    assert "quick_draw" not in games_now and "rps_arms" not in games_now
