"""Just Dance, "I dance, you copy me": the robot dances and the participant dances along.

One round, in plain words:
1. "Watch me first!" -> the robot plays one of its own dance routines (``config.dances``,
   motions.yaml group ``dance``). On the real Alpha Mini these are the built-in Blockly
   dances, which bring their own music, so nothing copyrighted ships with the repo.
   Pipi is silent while it dances (``ctx.silence``), the way Crocodile is.
2. "Now you! Copy my moves!" -> with ``dance_along`` the robot plays the SAME dance again
   while the participant copies it, so there is something to mirror instead of a memory
   test. Otherwise the participant just gets ``copy_s`` seconds.
3. Pipi praises whatever happened and celebrates.

NOBODY IS SCORED. This is a play-along game by design: no webcam, no vision model, no LLM
call, so it cannot mis-judge a child and it works with ``--no-camera`` and without an API
key. The round result is always ``danced``; ``winner`` stays None.

A dance the active body cannot play is skipped (``can_play_motion``), and a dance that fails
mid-round ends the round with ``abort`` so the session moves on; both are logged. Each dance
is used once per session while unused ones are left (like Crocodile's words).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from pipi_brain.games.base import Game, GameContext, RoundResult
from pipi_brain.games.config import JustDanceConfig
from pipi_brain.games.registry import game_info

GAME_ID = "just_dance"
REACTION_MOTIONS = frozenset({"excited", "celebrate"})
PRAISE_LINES = ("just_dance_praise_1", "just_dance_praise_2", "just_dance_praise_3")


class JustDance(Game):
    info = game_info(GAME_ID)
    has_fallback = False  # without a dance the body can play there is nothing to copy
    max_rounds = 1

    def __init__(self, config: JustDanceConfig) -> None:
        self._config = config
        self._used: set[str] = set()
        self._danced: list[str] = []

    def motions(self) -> frozenset[str]:
        return frozenset(self._config.dances) | REACTION_MOTIONS

    def rounds(self, mode: str) -> int:
        return self._config.rounds_demo if mode == "demo" else self._config.rounds_study

    def can_play(self) -> bool:
        """False once every dance has been used (the menu then stops offering it)."""
        return len(self._used) < len(self._config.dances)

    def start(self, ctx: GameContext) -> None:
        self._danced = []

    def progress(self) -> Mapping[str, Any]:
        return {"danced": tuple(self._danced)}

    async def explain(self, ctx: GameContext) -> None:
        await ctx.say_line("just_dance_rules", gesture="excited", expression="happy")

    async def play_round(self, ctx: GameContext, round_no: int) -> RoundResult:
        dance = self._pick(ctx)
        if dance is None:
            ctx.log("game_fallback", {"game": self.id, "reason": "no playable dance"})
            ctx.note("just dance: the body has no dance it can play")
            await ctx.say_line("just_dance_no_dance", expression="sad")
            return RoundResult(result="unavailable", abort=True)

        self._used.add(dance)
        await ctx.say_line("just_dance_watch", gesture="excited", expression="happy")
        with ctx.silence("just_dance: watch me"):
            if not await ctx.play_motion(dance):
                return self._failed(ctx, dance)

        await ctx.say_line("just_dance_copy", gesture="none", expression="happy")
        await ctx.wait(self._config.count_in_s)
        copied_along = False
        with ctx.silence("just_dance: your turn"):
            if self._config.dance_along:
                copied_along = await ctx.play_motion(dance)
            if not copied_along:
                await ctx.wait(self._config.copy_s)

        self._danced.append(dance)
        await self._praise(ctx, round_no)
        return RoundResult(
            result="danced",
            inputs={"dance": dance, "danced_along": copied_along},
            memory=f"We danced together, and you copied my {_spoken(dance)} moves!",
        )

    def _pick(self, ctx: GameContext) -> str | None:
        """An unused dance the active body can really play; None if there is none left."""
        playable = [
            dance
            for dance in self._config.dances
            if dance not in self._used and ctx.can_play_motion(dance)
        ]
        if not playable:
            # Every unused dance is unplayable here: allow a repeat rather than end the game.
            playable = [dance for dance in self._config.dances if ctx.can_play_motion(dance)]
        return ctx.rng.choice(playable) if playable else None

    def _failed(self, ctx: GameContext, dance: str) -> RoundResult:
        ctx.log("game_fallback", {"game": self.id, "dance": dance, "reason": "motion failed"})
        ctx.note(f"just dance: {dance} did not play")
        return RoundResult(result="motion_failed", inputs={"dance": dance}, abort=True)

    async def _praise(self, ctx: GameContext, round_no: int) -> None:
        line = PRAISE_LINES[(round_no - 1) % len(PRAISE_LINES)]
        await ctx.play_motion("celebrate")
        await ctx.say_line(line, expression="happy")

    async def finish(self, ctx: GameContext, results: Sequence[RoundResult]) -> str | None:
        if not self._danced:
            return None
        await ctx.say_line("just_dance_finish", gesture="excited", expression="happy")
        return f"We danced together: you copied my {_spoken(self._danced[-1])} moves!"


def _spoken(dance: str) -> str:
    """ "dance_chicken" -> "chicken dance" (how Pipi names it in a memory line)."""
    name = dance.removeprefix("dance_")
    return f"{name} dance" if name != "dab" else "dab"
