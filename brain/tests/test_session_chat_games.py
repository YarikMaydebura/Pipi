"""CHAT -> games: "let's play!" gets the real choice at once (Nov 29 session feedback).

In the real session the participant said "Let's play games" during CHAT and the chat LLM
improvised a game with wrong rules. Now the wish is recognised (keywords, then a small LLM
check for weaker words) and Pipi answers with the games it really offers, or starts the game
the participant named. These sessions offer what the robot offers (games.yaml: Crocodile and
the staring contest; no duel, no rock-paper-scissors).

Study (``session.first_game``: Crocodile): Crocodile always comes first, so every study
participant plays the same first game. "Let's play" names what comes after it, and a game the
participant names is played right after Crocodile (no menu). Demo (``first_game: null``): the
choice in CHAT is the first game.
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


def pick(word: str) -> str:
    return json.dumps({"word": word})


def play_check(wants: bool, game: str | None = None) -> str:
    return json.dumps({"wants_game": wants, "game": game})


def robot_session(fx: Fixtures, **kw: Any) -> Session:
    """Study flow: Crocodile is always the first game."""
    return make_session(*fx, offered=ROBOT_GAMES, session={"default_game": "staring"}, **kw)


def free_session(fx: Fixtures, **kw: Any) -> Session:
    """Demo flow: no fixed first game, the choice in CHAT is the first game."""
    session = {"default_game": "staring", "first_game": None}
    return make_session(*fx, offered=ROBOT_GAMES, session=session, **kw)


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
    s = free_session(
        fx,
        script=["Let's play games!", "crocodile"],
        llm=[OPENER, intent("start_game", "crocodile_robot")],
    )
    await chat_until(s, "GAME_CHOSEN")
    assert s.phases()[:3] == ["MIGRATE_OUT", "CHAT", "GAME_CHOSEN"]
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
    change = next(c for c in s.data("phase_change") if c["to"] == "GAME_CHOSEN")
    assert change["trigger"] == "auto"
    assert s.data("game_start")[0]["game"] == "crocodile_robot"


async def test_naming_a_game_starts_it_at_once(fx: Fixtures) -> None:
    s = free_session(fx, script=["Can we play the staring contest?"], llm=[OPENER])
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
    s = free_session(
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
    s = free_session(
        fx,
        script=["a game would be fun now", "crocodile"],
        llm=[OPENER, play_check(True), intent("start_game", "crocodile_robot")],
    )
    await chat_until(s, "GAME_CHOSEN")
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
    s = free_session(fx, script=["let's play"], llm=[OPENER])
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


# --- study: Crocodile always first ---------------------------------------------------------------

FIRST_THEN = "Okay! We start with Crocodile, and after that you can pick a staring contest."


async def test_in_the_study_lets_play_starts_crocodile_and_names_what_comes_next(
    fx: Fixtures,
) -> None:
    s = robot_session(fx, script=["Let's play games!"], llm=[OPENER])
    await chat_until(s, "GAME_CROCODILE")
    assert s.phases()[:3] == ["MIGRATE_OUT", "CHAT", "GAME_CROCODILE"]
    assert FIRST_THEN in s.pipi_said() and OFFER not in s.pipi_said()
    assert "chat_transition" not in s.pipi_lines()
    assert "game_intent" not in purposes(s)  # no question, so no intent check
    assert s.data("game_choice") == [
        {
            "heard": "Let's play games!",
            "game": None,
            "method": "keyword",
            "action": "play",
            "context": "chat",
            "after": "crocodile_robot",
        }
    ]
    change = next(c for c in s.data("phase_change") if c["to"] == "GAME_CROCODILE")
    assert change["trigger"] == "user"


async def test_in_the_study_a_named_game_is_played_right_after_crocodile(
    fx: Fixtures,
) -> None:
    s = robot_session(
        fx,
        # Crocodile: bird in round 1, boxer in round 2 (as in test_session_games)
        script=["Can we play the staring contest?", ("a bird", 3), ("boxer!", 5)],
        llm=[OPENER, pick("bird"), pick("boxer")],
    )
    await chat_until(s, "GAME_CHOSEN")
    assert s.phases()[:4] == ["MIGRATE_OUT", "CHAT", "GAME_CROCODILE", "GAME_CHOSEN"]  # no menu
    said = s.pipi_said()
    assert (
        "Ooh, a staring contest! First a quick round of Crocodile, then a staring contest." in said
    )
    assert "And now a staring contest, like you wanted!" in said
    assert [d["game"] for d in s.data("game_start")] == ["crocodile_robot", "staring"]
    assert s.data("game_choice") == [
        {
            "heard": "Can we play the staring contest?",
            "game": "staring",
            "method": "keyword",
            "context": "chat",
            "after": "crocodile_robot",
        }
    ]
    assert s.ctl.state.next_game is None  # used once


async def test_in_the_study_the_woz_ending_crocodile_opens_the_menu(fx: Fixtures) -> None:
    """The experimenter took over: the menu asks again instead of the remembered game."""
    s = robot_session(fx, script=["Can we play the staring contest?"], llm=[OPENER])
    task = s.start()
    assert (await s.woz("goto_phase", phase="CHAT")).ok
    await s.until_phase("GAME_CROCODILE")
    assert (await s.woz("end_game")).ok
    await s.until_phase("GAME_MENU")
    await s.woz("end_session")
    await task
    assert s.phases()[:4] == ["MIGRATE_OUT", "CHAT", "GAME_CROCODILE", "GAME_MENU"]
    assert s.ctl.state.next_game is None


async def test_in_the_study_naming_crocodile_just_starts_it(fx: Fixtures) -> None:
    s = robot_session(fx, script=["Let's play crocodile"], llm=[OPENER])
    await chat_until(s, "GAME_CROCODILE")
    assert "Okay, Crocodile it is!" in s.pipi_said() and FIRST_THEN not in s.pipi_said()
    assert s.ctl.state.next_game is None


async def test_in_the_study_without_the_robot_the_choice_is_free(fx: Fixtures) -> None:
    """On the screen Crocodile cannot be played: the participant picks from what is left."""
    s = robot_session(
        fx,
        robot_connected=False,
        script=["Let's play games!", "the staring contest"],
        llm=[OPENER, intent("start_game", "staring")],
    )
    await chat_until(s, "GAME_CHOSEN")
    assert FIRST_THEN not in s.pipi_said()
    assert "Okay! Do you want to play a staring contest?" in s.pipi_said()
    assert s.data("game_start")[0]["game"] == "staring"


# --- running out of time (Dec 3 test: the timer cut a participant off mid-answer) -------------

CLOSING = "Just Dance sounds so fun, let's come back to it! First, I have a challenge for you!"


def out_of_time_session(fx: Fixtures, hand_over: list[Any]) -> Session:
    """One exchange, then the clock is up: ``hand_over`` answers the closing LLM call."""
    one_exchange = [OPENER, play_check(False), turn("Cool! Which one is your favourite?")]
    return make_session(
        *fx,
        offered=ROBOT_GAMES,
        script=["I play a lot of games", None, None],
        llm=[*one_exchange, *hand_over],
        session={"default_game": "staring", "chat_max_s": 0.5, "turn_grace_s": 0},
    )


async def test_running_out_of_time_hands_over_on_the_subject_it_was_on(fx: Fixtures) -> None:
    """Pipi closes the topic in its own words instead of cutting to the games."""
    s = out_of_time_session(fx, [turn(CLOSING)])
    await chat_until(s, "GAME_CROCODILE")

    assert CLOSING in s.pipi_said()
    assert "chat_transition" not in s.pipi_lines()  # never the abrupt challenge line
    moved = [c for c in s.data("phase_change") if c["from"] == "CHAT"][0]
    assert moved["trigger"] == "timer"  # still logged as the timer ending the chat


async def test_the_hand_over_is_told_not_to_ask_or_to_promise_a_game(fx: Fixtures) -> None:
    """The two things that made the Dec 3 switch feel broken are ruled out in the prompt."""
    s = out_of_time_session(fx, [turn(CLOSING)])
    await chat_until(s, "GAME_CROCODILE")

    asked = " ".join(m["content"] for call in s.chat.calls for m in call)
    assert "Do NOT ask a question" in asked
    assert "Do NOT name, offer or promise any game" in asked


async def test_a_failed_hand_over_falls_back_to_the_fixed_line(fx: Fixtures) -> None:
    # the engine retries once, so the hand-over only falls back when both attempts fail
    s = out_of_time_session(fx, [RuntimeError("no network"), RuntimeError("again")])
    await chat_until(s, "GAME_CROCODILE")

    assert "chat_transition_timer" in s.pipi_lines()
    assert "chat_transition" not in s.pipi_lines()


async def test_a_chat_that_ends_on_its_own_keeps_the_normal_transition(fx: Fixtures) -> None:
    """Exchanges used up (not the clock): the ordinary line, logged as `auto`."""
    s = robot_session(
        fx,
        script=["I play a lot of games", None, None],
        llm=[OPENER, play_check(False), turn("Cool! Which one is your favourite?")],
    )
    await chat_until(s, "GAME_CROCODILE")

    lines = s.pipi_lines()
    assert "chat_transition" in lines and "chat_transition_timer" not in lines
