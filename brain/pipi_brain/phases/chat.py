"""CHAT: short talk about the participant's interest (max N exchanges or ``chat_max_s``; an
exchange in progress when the time is up is finished first, ``session.turn_grace_s``).

The robot opens with something it remembers (an identity cue, logged as
``memory_reference``), reacts with a gesture each turn, then: "Okay, I have a challenge for
you!" -> GAME_CROCODILE (demo mode, ``session.first_game: null``: straight to GAME_MENU).

Running out of time (Dec 3 test: the timer cut a participant off one beat after Pipi had
asked them something, which read as incoherent). ``turn_grace_s`` finishes the exchange that
is under way, and then a timer ending parks the topic in Pipi's own words ("we can come back
to that!", fallback ``chat_transition_timer``) instead of the abrupt ``chat_transition``.

"Let's play!" (Nov 29 feedback): as soon as the participant says they want to play, the chat
ends and Pipi offers the REAL choice ("Okay! We can play Crocodile or a staring contest. Which
one?"), or starts the game they named at once (``phases/games.choose_from_chat``). The wish is
recognised by keyword first (games.yaml ``play_intent``) and by a small LLM check only for a
weaker word ("play", "game"); the chat LLM never gets to improvise game rules.
"""

from __future__ import annotations

from dataclasses import dataclass

from pipi_brain.games.intent import PlayWish, chat_play_wish
from pipi_brain.phases.context import Next, PhaseContext
from pipi_brain.phases.conversation import Heard, listen, reply
from pipi_brain.phases.game_context import SessionGameContext
from pipi_brain.phases.games import choose_from_chat
from pipi_brain.protocol import Phase

OPENER_EVENT = "<event: the break just started; open the chat with something you remember>"
TRANSITION_EVENT = "<event: chat time is up; you are moving on to a game now>"
TRANSITION_INSTRUCTION = (
    "End the chat in ONE short sentence. Pick up the last thing they talked about, say you "
    "can come back to it later, and add that you have a challenge for them. Do NOT ask a "
    "question: nobody will answer it. Do NOT name, offer or promise any game or activity."
)


@dataclass(frozen=True)
class _WantsToPlay:
    wish: PlayWish
    heard: Heard


async def run(ctx: PhaseContext) -> Next:
    timer = ctx.countdown("chat", ctx.session.chat_max_s)
    # Time up mid-exchange: the participant is heard out and answered first (turn_grace_s).
    outcome = await ctx.until(timer, lambda: _chat(ctx), grace_s=ctx.session.turn_grace_s)
    if isinstance(outcome, _WantsToPlay):  # outside the chat timer: the choice takes its time
        return await choose_from_chat(ctx, outcome.wish, outcome.heard)
    # Out of time (the timer cut the chat once the exchange under way had finished). Pipi
    # closes the subject it was actually on instead of cutting to the games: the abrupt
    # switch read as incoherent in the Dec 3 test.
    out_of_time = outcome is None
    if out_of_time:
        await _hand_over(ctx)
    else:
        await ctx.say_line("chat_transition", gesture="excited", expression="determined")
    first_stop: Phase = "GAME_MENU" if ctx.session.first_game is None else "GAME_CROCODILE"
    return Next(first_stop, "timer" if out_of_time else "auto")


async def _hand_over(ctx: PhaseContext) -> None:
    """Close the chat on the subject it was on, in Pipi's own words.

    The LLM sees the conversation, so it can pick up the last thing the participant said
    ("Just Dance sounds amazing, let's come back to that!") instead of the fixed line, which
    ignores the topic. It may not ask anything (a question nobody answers is what made the
    Dec 3 switch feel broken) and may not name a game (Pipi once offered to pick a Just Dance
    song that did not exist). A failed or slow call falls back to ``chat_transition_timer``.
    """
    await reply(
        ctx,
        TRANSITION_EVENT,
        fallback_line="chat_transition_timer",
        extra_instruction=TRANSITION_INSTRUCTION,
        gesture="excited",
    )


async def _chat(ctx: PhaseContext) -> bool | _WantsToPlay:
    memory = ctx.state.memory
    referenced = [
        field
        for field, known in (("interests", bool(memory.interests)), ("name", bool(memory.name)))
        if known and ctx.app.cues.memory_references
    ]
    await reply(ctx, OPENER_EVENT, fallback_line="chat_fallback_opener")
    if not ctx.state.last_reply_fallback:
        ctx.memory_reference(referenced)
    for _ in range(ctx.session.chat_max_exchanges):
        heard = await listen(ctx, silence_s=ctx.app.timers.silence_reprompt_s, reprompt=True)
        if not isinstance(heard, Heard):
            return True
        wish = await _play_wish(ctx, heard.text)
        if wish is not None:
            return _WantsToPlay(wish, heard)
        await reply(ctx, heard.text, heard=heard, fallback_line="chat_fallback")
        if ctx.state.last_reply_fallback:
            return True  # no LLM: one friendly line, then on to the games
    return True


async def _play_wish(ctx: PhaseContext, text: str) -> PlayWish | None:
    game_ctx = SessionGameContext(ctx)
    available = ctx.registry.available(game_ctx.capabilities)
    return await chat_play_wish(
        game_ctx,
        text,
        registry=ctx.registry,
        available=[game.info for game in available],
        config=ctx.games.config.play_intent,
    )
