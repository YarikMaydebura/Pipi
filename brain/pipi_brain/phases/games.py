"""GAME_CROCODILE, GAME_MENU, GAME_CHOSEN (docs/INTERACTION_FLOW.md, docs/GAMES.md §4-5).

- GAME_CROCODILE plays the fixed first game (``session.first_game``; study: always
  ``crocodile_robot``, so every participant starts the same way). A game the participant named
  in CHAT ("can we play the staring contest?") is played right after it, without the menu.
  Demo mode has no fixed first game: straight to the menu.
- GAME_MENU: "What do you want to play next?" Only games that are built AND possible right
  now are offered. The answer goes to the LLM intent parser (keyword map as the fallback).
  One clarifying question; a second failure or silence -> the default game.
- GAME_CHOSEN runs the chosen game. Study mode: one chosen game, then the goodbye. Demo mode
  (``session.game_loop``): back to the menu until the participant says they are done.

The games themselves live in ``pipi_brain/games/`` and are driven by ``games/runner.py``.

Not built yet (M6): ``staring``, ``rps_arms``, ``crocodile_human``. They are known (Pipi
understands "the blinking game" and says it cannot play it yet) but never offered, and the
WoZ ``start_game`` refuses them with a clear error. There is no placeholder game any more.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from pipi_brain.games.base import Game, GameInfo, GameOutcome
from pipi_brain.games.intent import PlayWish, understand, yes_or_no
from pipi_brain.games.runner import run_game
from pipi_brain.phases.context import Next, PhaseContext
from pipi_brain.phases.conversation import Heard, listen
from pipi_brain.phases.flow import Trigger, successor
from pipi_brain.phases.game_context import SessionGameContext, capabilities
from pipi_brain.protocol import Phase

MAX_MENU_FAILURES = 2  # unclear answers before Pipi picks the default game
STOP = "stop"


def spoken_options(games: Sequence[GameInfo]) -> str:
    """["Crocodile", "a duel", "x"] -> "Crocodile, a duel or x" (for the menu lines)."""
    phrases = [info.phrase for info in games]
    if len(phrases) <= 1:
        return "".join(phrases)
    return f"{', '.join(phrases[:-1])} or {phrases[-1]}"


# --- GAME_CROCODILE / GAME_CHOSEN ----------------------------------------------------------------


async def run_crocodile(ctx: PhaseContext) -> Next:
    first = ctx.session.first_game
    if first is None:  # demo: any game first
        return Next("GAME_MENU")
    outcome = await _play(ctx, first)
    # Cleared only now: after an emergency stop, `resume` replays Crocodile with the wish kept.
    wish, ctx.state.next_game = ctx.state.next_game, None
    after = _after_game(ctx, "GAME_CROCODILE", outcome)
    if wish is None or after.phase != "GAME_MENU":
        return after
    game = ctx.registry.implementation(wish)
    if game is None or not ctx.registry.offerable(game, capabilities(ctx)):
        return after  # no longer possible (e.g. the camera failed): the normal menu
    ctx.state.chosen_game = wish
    await ctx.say_line("game_wish_next", gesture="excited", game=game.info.phrase)
    return Next("GAME_CHOSEN", after.trigger)


async def run_chosen(ctx: PhaseContext) -> Next:
    game = ctx.state.chosen_game or ctx.session.default_game
    outcome = await _play(ctx, game)
    # Cleared only now: after an emergency stop, `resume` restarts this phase with the same game.
    ctx.state.chosen_game = None
    return _after_game(ctx, "GAME_CHOSEN", outcome)


def _after_game(ctx: PhaseContext, phase: Phase, outcome: GameOutcome | None) -> Next:
    """Where to go after a game: the participant's wish first, else the normal flow."""
    loop = ctx.session.game_loop
    if outcome is not None and outcome.result == "stopped":
        return Next("ROBOT_GOODBYE", "user")
    if outcome is not None and outcome.result == "another_game":
        if phase == "GAME_CHOSEN" and not loop:
            return Next("ROBOT_GOODBYE", "user")  # study: only one chosen game
        wanted = ctx.registry.implementation(outcome.next_game or "")
        if wanted is not None and ctx.registry.offerable(wanted, capabilities(ctx)):
            ctx.state.chosen_game = wanted.id  # they already said which one: skip the menu
            return Next("GAME_CHOSEN", "user")
        return Next("GAME_MENU", "user")
    return Next(successor(phase, game_loop=loop) or "ROBOT_GOODBYE")


async def _play(ctx: PhaseContext, game_id: str) -> GameOutcome | None:
    """Run a built game. Unbuilt games never get here (menu, WoZ and config refuse them)."""
    game = ctx.registry.implementation(game_id)
    if game is None:
        ctx.log("game_start", {"game": game_id, "placeholder": False, "error": "not built"})
        ctx.log("game_end", {"game": game_id, "placeholder": False, "result": "unavailable"})
        ctx.events.alert("error", f"Game {game_id} is not built yet: skipped.")
        return None
    ctx.state.last_game = game_id
    return await run_game(game, SessionGameContext(ctx), registry=ctx.registry)


# --- CHAT: "let's play!" -------------------------------------------------------------------------


async def choose_from_chat(ctx: PhaseContext, wish: PlayWish, heard: Heard) -> Next:
    """The participant asked to play during CHAT: the real choice at once, then the game.

    A named game Pipi offers starts right away ("Okay, Crocodile it is!"). Otherwise Pipi
    names the offered games ("Okay! We can play Crocodile or a staring contest. Which one?")
    and listens exactly like the menu (one clarifying question, then the default game). The
    chosen game is the first game of the break (demo).

    Study (a fixed first game that can be played now): Crocodile always comes first, see
    ``_first_game_first``.
    """
    game_ctx = SessionGameContext(ctx)
    available = ctx.registry.available(game_ctx.capabilities)
    timing = {"start": heard.start, "stt_ms": heard.stt_ms}
    if not available:
        _log_choice(ctx, heard.text, None, "none_available", context="chat")
        ctx.events.alert("warning", "No game can be played right now: Pipi says goodbye.")
        return Next("ROBOT_GOODBYE")
    offered = {game.id: game.info for game in available}
    if ctx.session.first_game in offered:
        return await _first_game_first(ctx, wish, heard, offered)
    options = spoken_options(list(offered.values()))
    if wish.game in offered:
        _log_choice(ctx, heard.text, wish.game, wish.method, context="chat")
        phrase = offered[wish.game].phrase
        await ctx.say_line("game_chosen", gesture="excited", game=phrase, **timing)
        return _first_game(ctx, wish.game, "user")
    if wish.game is not None:  # a game Pipi knows but does not offer (e.g. the duel)
        extra = {"action": "play", "available": False, "context": "chat"}
        _log_choice(ctx, heard.text, wish.game, wish.method, **extra)
        await ctx.say_line("game_unavailable", options=options, **timing)
    else:
        _log_choice(ctx, heard.text, None, wish.method, action="play", context="chat")
        line = "game_offer" if len(available) > 1 else "game_offer_one"
        await ctx.say_line(line, gesture="think", options=options, **timing)
    choice, trigger = await _ask_game(ctx, game_ctx, available, options, context="chat")
    if choice == STOP:
        return Next("ROBOT_GOODBYE", "user")
    return _first_game(ctx, choice, trigger)


async def _first_game_first(
    ctx: PhaseContext, wish: PlayWish, heard: Heard, offered: dict[str, GameInfo]
) -> Next:
    """Study: "let's play" always starts the fixed first game, so every participant plays
    Crocodile first. Pipi says what comes after it; a game they named is kept for right after
    Crocodile (``state.next_game``), anything else is chosen in the menu as usual."""
    first = str(ctx.session.first_game)
    timing = {"start": heard.start, "stt_ms": heard.stt_ms}
    extra: dict[str, Any] = {"context": "chat", "after": first}
    first_phrase = offered[first].phrase
    later = [info for game_id, info in offered.items() if game_id != first]
    if wish.game == first:
        _log_choice(ctx, heard.text, first, wish.method, context="chat")
        await ctx.say_line("game_chosen", gesture="excited", game=first_phrase, **timing)
    elif wish.game in offered:
        _log_choice(ctx, heard.text, wish.game, wish.method, **extra)
        ctx.state.next_game = wish.game
        phrase = offered[wish.game].phrase
        values = {"game": phrase, "first": first_phrase, **timing}
        await ctx.say_line("game_first_wish", gesture="excited", **values)
    else:  # no game named, or one Pipi does not offer (logged as such)
        unavailable = {"available": False} if wish.game is not None else {}
        _log_choice(ctx, heard.text, wish.game, wish.method, action="play", **unavailable, **extra)
        if later:
            values = {"first": first_phrase, "options": spoken_options(later), **timing}
            await ctx.say_line("game_first_then", gesture="excited", **values)
        else:
            await ctx.say_line("game_chosen", gesture="excited", game=first_phrase, **timing)
    return Next("GAME_CROCODILE", "user")


def _first_game(ctx: PhaseContext, game_id: str, trigger: Trigger) -> Next:
    if game_id == ctx.session.first_game:
        return Next("GAME_CROCODILE", trigger)
    ctx.state.chosen_game = game_id
    return Next("GAME_CHOSEN", trigger)


# --- GAME_MENU -----------------------------------------------------------------------------------


async def run_menu(ctx: PhaseContext) -> Next:
    game_ctx = SessionGameContext(ctx)
    available = ctx.registry.available(game_ctx.capabilities)
    if not available:
        _log_choice(ctx, None, None, "none_available")
        ctx.events.alert("warning", "No game can be played right now: Pipi says goodbye.")
        return Next("ROBOT_GOODBYE")
    options = spoken_options([game.info for game in available])
    ctx.state.next_game = None  # the menu asks again (e.g. the WoZ jumped here)
    question = "game_menu" if len(available) > 1 else "game_menu_one"
    await ctx.say_line(question, gesture="think", options=options)
    choice, trigger = await _ask_game(ctx, game_ctx, available, options)
    if choice == STOP:
        return Next("ROBOT_GOODBYE", "user")
    ctx.state.chosen_game = choice
    return Next("GAME_CHOSEN", trigger)


async def _ask_game(
    ctx: PhaseContext,
    game_ctx: SessionGameContext,
    available: Sequence[Game],
    options: str,
    *,
    context: str | None = None,
) -> tuple[str, Trigger]:
    """(game id or STOP, why). Unclear twice or silent -> the default game.
    ``context``: logged with each ``game_choice`` ("chat"; None = the menu)."""
    infos = [game.info for game in available]
    offered = {info.id: info for info in infos}
    failures = 0
    listed = False
    heard_text: str | None = None
    where: dict[str, Any] = {"context": context} if context else {}
    while True:
        ctx.countdown("game_menu", ctx.session.game_menu_s)  # shown in the WoZ panel
        heard = await listen(ctx, silence_s=ctx.session.game_menu_s, reprompt=False)
        if not isinstance(heard, Heard):  # silent, or not understood twice
            return await _default_game(ctx, available, heard_text, **where), "timer"
        heard_text = heard.text
        understood = await understand(
            game_ctx,
            heard.text,
            registry=ctx.registry,
            available=infos,
            last_game=ctx.state.last_game,
        )
        intent, method = understood.intent, understood.method
        if len(infos) == 1 and intent.action in ("unknown", "clarify"):
            answer = yes_or_no(heard.text, infos[0].id)  # "Do you want to play a duel?" - "yes"
            if answer is not None:
                intent, method = answer, "keyword"
        timing = {"start": heard.start, "stt_ms": heard.stt_ms}
        if intent.action == "stop":
            _log_choice(ctx, heard.text, None, method, action="stop", **where)
            return STOP, "user"
        if intent.action == "start_game" and intent.game in offered:
            _log_choice(ctx, heard.text, intent.game, method, **where)
            phrase = offered[intent.game].phrase
            await ctx.say_line("game_chosen", gesture="excited", game=phrase, **timing)
            return intent.game, "auto"
        if intent.action == "list_games" and not listed:
            listed = True  # answering "which games are there?" is not a failure
            await ctx.say_line("game_menu_list", options=options, **timing)
            continue
        failures += 1
        unavailable = intent.action == "start_game"  # a game Pipi knows but cannot play now
        if unavailable:
            _log_choice(ctx, heard.text, intent.game, method, available=False, **where)
        else:
            ctx.log("clarification", {"reason": "unclear_intent"})
        if failures >= MAX_MENU_FAILURES:
            return await _default_game(ctx, available, heard_text, **where), "auto"
        line = "game_unavailable" if unavailable else "game_menu_clarify"
        await ctx.say_line(line, options=options, **timing)


async def _default_game(
    ctx: PhaseContext, available: Sequence[Game], heard: str | None, **extra: Any
) -> str:
    """No clear choice: ``session.default_game`` (or the first game that can be played)."""
    by_id = {game.id: game for game in available}
    game = by_id.get(ctx.session.default_game, available[0])
    _log_choice(ctx, heard, game.id, "default", **extra)
    await ctx.say_line("game_choice_default", gesture="excited", game=game.info.phrase)
    return game.id


def _log_choice(
    ctx: PhaseContext, heard: str | None, game: str | None, method: str, **extra: Any
) -> None:
    ctx.log("game_choice", {"heard": heard, "game": game, "method": method, **extra})
