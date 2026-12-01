"""Crocodile: the robot acts something out, the participant guesses (docs/GAMES.md §3.1).

One round, in plain words:
1. A word is picked ONLY from ``games.yaml -> crocodile.words`` and never twice in a session,
   and only if the active body can act it (motions.yaml + the body itself: the real robot has
   fewer moves, and a word whose move is not switched on there is never offered).
   The LLM may choose among the unused words (while Pipi says "watch closely!"); if it fails
   or answers something that is not in the list, the word is picked at random.
2. Acting: eyes ``determined`` and the word's motion. The fake robot HOLDS (loops) an acting
   motion until the next motion; it is sent again every few seconds anyway, which keeps a
   body with one-shot motions acting too. While acting and listening Pipi does NOT speak:
   those steps run inside ``ctx.silence(...)``, which blocks every ``say`` in code, and
   listening is quiet (no "say that again?").
3. Each guess is judged: a guess that contains the word or a synonym is correct at once;
   anything else goes to the LLM (``{"correct", "close"}``); if the LLM fails, the keyword
   lists decide. EVERY wrong guess gets a short fixed reaction (Nov 29 feedback: silence felt
   broken): close -> nod + "Ooh, so close!" / "Warmer!"; wrong -> head shake + "Nope!" /
   "Not quite!" / "Try again!" (rotating). The head shake / nod ends the acting motion, so
   Pipi never talks over it; then the acting goes on. Reaction lines are fixed (TTS-cached).
4. "I don't know" / "hint" / "I don't understand" (``help_words``) is not a guess: the first
   time Pipi gives the word's ``hint`` ("It's about music!"), the second time it reveals the
   answer and moves on. After ``hint_after_wrong`` wrong guesses the hint comes by itself:
   the robot stands still, "look!" eyes, says the hint and shows the motion again from its
   start. A hint never contains the word (checked at startup). After ``max_wrong_guesses`` or
   ``round_timeout_s`` Pipi reveals the answer.
5. Correct -> celebrate + praise line. The celebrate / shrug motion also ends the held acting
   motion.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from pipi_brain.dialogue.schemas import InvalidModelOutput, parse_model
from pipi_brain.games.base import ChatMessage, Game, GameContext, RoundResult
from pipi_brain.games.config import CrocodileConfig, CrocodileWord, names_term
from pipi_brain.games.registry import contains_phrase, game_info
from pipi_brain.phases.clock import cancel_and_wait

ACTING = "crocodile_acting"
TIME_EPSILON_S = 1e-3
JudgeMethod = Literal["keyword", "llm", "keyword_fallback"]
# Short fixed reactions to a wrong / close guess (lines.yaml), used in turn for variety.
WRONG_LINES: tuple[str, ...] = ("crocodile_wrong_1", "crocodile_wrong_2", "crocodile_wrong_3")
CLOSE_LINES: tuple[str, ...] = ("crocodile_close_1", "crocodile_close_2")
HINT_LINE = "crocodile_hint"  # "Here's a hint: {hint}"
HINT_LINE_NO_TEXT = "crocodile_hint_watch"  # a word without a hint: "Watch closely!"


class GuessVerdict(BaseModel):
    """The guess-judge JSON (docs/PERSONA_AND_PROMPTS.md §5). ``say`` is never spoken."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    correct: bool
    close: bool = False


class WordPick(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    word: str


@dataclass(frozen=True)
class Verdict:
    correct: bool
    close: bool
    method: JudgeMethod


@dataclass(frozen=True)
class _Acting:
    """What happened while the robot was acting (until the guess or the reveal)."""

    result: Literal["guessed", "revealed", "motion_failed"]
    guesses: tuple[dict[str, Any], ...] = ()
    wrong: int = 0
    motion_repeats: int = 0
    reveal_reason: str | None = None
    hints: tuple[dict[str, Any], ...] = ()  # {"reason": "wrong_guesses" | "asked", ...}
    help_requests: tuple[dict[str, Any], ...] = ()  # "I don't know": {"text", "action", ...}
    reactions: tuple[dict[str, Any], ...] = ()  # {"line", "after": "wrong" | "close", ...}

    @property
    def hint_given(self) -> bool:
        return bool(self.hints)


@dataclass
class _RoundLog:
    """The running round, collected while it happens (frozen into ``_Acting`` at the end)."""

    started: float
    guesses: list[dict[str, Any]] = field(default_factory=list)
    hints: list[dict[str, Any]] = field(default_factory=list)
    help_requests: list[dict[str, Any]] = field(default_factory=list)
    reactions: list[dict[str, Any]] = field(default_factory=list)
    wrong: int = 0
    repeats: int = 0

    def ms(self, now: float) -> int:
        return round((now - self.started) * 1000)

    def done(
        self, result: Literal["guessed", "revealed", "motion_failed"], reason: str | None = None
    ) -> _Acting:
        return _Acting(
            result,
            tuple(self.guesses),
            self.wrong,
            self.repeats,
            reveal_reason=reason,
            hints=tuple(self.hints),
            help_requests=tuple(self.help_requests),
            reactions=tuple(self.reactions),
        )


def asks_for_help(text: str, help_words: Sequence[str]) -> bool:
    """ "I don't know", "hint", "I don't understand" (games.yaml ``help_words``)."""
    plain = text.replace("’", "'")  # speech-to-text may write a curly apostrophe
    return any(contains_phrase(plain, word) for word in help_words)


def mentions(text: str, term: str) -> bool:
    """True if ``text`` contains ``term`` as whole words (a plural "s" is fine)."""
    return names_term(text, term)


def negated(text: str) -> bool:
    """ "It's not a bird", "no bird": the word is there, but it is not the guess."""
    return re.search(r"\b(?:not|no|never)\b|n't\b", text.casefold()) is not None


def judge_by_keywords(guess: str, word: CrocodileWord) -> tuple[bool, bool]:
    """(correct, close) from the word, its synonyms and its ``close`` list. No LLM.

    A negated sentence is never correct here (the LLM gets to judge it instead).
    """
    named = any(mentions(guess, term) for term in (word.word, *word.synonyms))
    correct = named and not negated(guess)
    close = not correct and any(mentions(guess, term) for term in word.close)
    return correct, close


def build_judge_messages(word: CrocodileWord, guess: str) -> list[ChatMessage]:
    accepted = ", ".join(word.synonyms) or "(none)"
    system = (
        "You judge one guess in a game of charades. Pipi, a small robot, silently acts out: "
        f'"{word.word}". Other answers that also count as correct: {accepted}.\n'
        "The participant's guess comes from speech recognition.\n"
        'Return ONLY valid JSON (no markdown, no extra text): {"correct": true or false, '
        '"close": true or false}\n'
        "- correct: the guess means the target or one of the accepted answers (plurals, verb "
        "forms and small recognition mistakes are fine).\n"
        "- close: not correct, but in the right direction (a related thing or activity).\n"
        '- A question, a comment or "I don\'t know" is neither.'
    )
    return [{"role": "system", "content": system}, {"role": "user", "content": guess}]


def build_pick_messages(
    words: Sequence[CrocodileWord], interests: Sequence[str]
) -> list[ChatMessage]:
    likes = ", ".join(interests) or "unknown"
    system = (
        "Pick the next thing that Pipi, a small robot, acts out in a game of charades.\n"
        f"Choose exactly ONE word from this list: {[word.word for word in words]}\n"
        f"The participant likes: {likes}. Prefer a word that fits; otherwise pick any.\n"
        'Return ONLY valid JSON (no markdown, no extra text): {"word": "<a word from the list>"}'
    )
    return [{"role": "system", "content": system}, {"role": "user", "content": "<pick a word>"}]


class CrocodileRobot(Game):
    info = game_info("crocodile_robot")

    def __init__(self, config: CrocodileConfig) -> None:
        self._config = config
        self.max_rounds = max(config.rounds_study, config.rounds_demo)
        self._used: set[str] = set()  # words already acted in this session
        self._progress: dict[str, Any] = {}  # the running round, for the log if it is cut short
        # Can the active body act this motion? Set at each game start (the body may change
        # between games); before the first game every word counts.
        self._can_act: Callable[[str], bool] = lambda _motion: True
        # how many wrong / close reactions were said: each list is used in turn, for variety
        self._said: dict[str, int] = {"wrong": 0, "close": 0}

    def hint_values(self) -> tuple[str, ...]:
        """Every word hint (to pre-synthesize the crocodile_hint lines: instant hints)."""
        return tuple(word.hint for word in self._config.words if word.hint)

    def motions(self) -> frozenset[str]:
        acting = {word.motion for word in self._config.words}
        return frozenset(acting | {"celebrate", "nod", "shake_head", "shrug", "idle"})

    def start(self, ctx: GameContext) -> None:
        self._can_act = ctx.can_play_motion

    def can_play(self) -> bool:
        return bool(self._unused())

    def progress(self) -> dict[str, Any]:
        return dict(self._progress)

    def rounds(self, mode: str) -> int:
        return max(1, min(self._config.rounds_for(mode), len(self._unused())))

    async def explain(self, ctx: GameContext) -> None:
        await ctx.say_line("crocodile_rules", gesture="excited", expression="happy")

    async def play_round(self, ctx: GameContext, round_no: int) -> RoundResult:
        # Only words the active body can act (the real robot has fewer moves than the fake one).
        self._can_act = ctx.can_play_motion
        unused = self._unused()
        if not unused:
            return RoundResult("no_words_left", abort=True)
        # The word is chosen while Pipi says the intro line: no waiting for the participant.
        pick = asyncio.ensure_future(self._pick_word(ctx, unused))
        try:
            intro = "crocodile_watch" if round_no == 1 else "crocodile_next"
            await ctx.say_line(intro, expression="determined")
            word, picked_by = await pick
        finally:
            await cancel_and_wait([pick])
        self._used.add(word.word)
        self._progress = {"word": word.word, "motion": word.motion, "word_pick": picked_by}
        ctx.note(f"crocodile round {round_no}: acting '{word.word}' ({word.motion})")
        started = ctx.now()
        acting = await self._act(ctx, word, started)  # silent while acting (see _show/_listen)
        acting_ms = round((ctx.now() - started) * 1000)
        memory = await self._react(ctx, word, acting)
        return RoundResult(
            result=acting.result,
            winner="participant" if acting.result == "guessed" else None,
            inputs={
                "word": word.word,
                "motion": word.motion,
                "word_pick": picked_by,
                "guesses": list(acting.guesses),
                "wrong_guesses": acting.wrong,
                "hint_given": acting.hint_given,
                "hints": list(acting.hints),
                "help_requests": list(acting.help_requests),
                "reactions": list(acting.reactions),
                "motion_repeats": acting.motion_repeats,
                "reveal_reason": acting.reveal_reason,
            },
            timings={"acting_ms": acting_ms},
            memory=memory,
            abort=acting.result == "motion_failed",
        )

    # --- 1. the word ---------------------------------------------------------------------------

    def _unused(self) -> list[CrocodileWord]:
        """Words not acted yet that the active body can act (a word without a playable move,
        e.g. a lab move that is not switched on, is never offered)."""
        return [
            word
            for word in self._config.words
            if word.word not in self._used and self._can_act(word.motion)
        ]

    async def _pick_word(
        self, ctx: GameContext, unused: Sequence[CrocodileWord]
    ) -> tuple[CrocodileWord, str]:
        """(word, "llm" | "random"). The LLM can only choose a word that is in ``unused``."""
        by_name = {word.word.casefold(): word for word in unused}

        def parse(raw: str) -> CrocodileWord:
            name = parse_model(raw, WordPick).word.strip().casefold()
            if name not in by_name:
                raise InvalidModelOutput(f"'{name}' is not one of the unused words")
            return by_name[name]

        if self._config.llm_picks_word and len(unused) > 1:
            interests = [interest.label for interest in ctx.memory.interests]
            picked = await ctx.ask_json(
                build_pick_messages(unused, interests), parse, purpose="crocodile_word"
            )
            if picked is not None:
                return picked, "llm"
        return ctx.rng.choice(list(unused)), "random"

    # --- 2. + 3. acting and guessing (silent) --------------------------------------------------

    async def _act(self, ctx: GameContext, word: CrocodileWord, started: float) -> _Acting:
        config = self._config
        track = _RoundLog(started)
        with ctx.silence(ACTING):  # never a word while acting
            await ctx.set_eyes("determined")
            if not (await ctx.play_motion(word.motion) or await ctx.play_motion(word.motion)):
                return track.done("motion_failed")
        deadline = started + config.round_timeout_s
        while True:
            left_s = deadline - ctx.now()
            if left_s <= TIME_EPSILON_S:
                return track.done("revealed", "timeout")
            with ctx.silence(ACTING):  # quiet listening: no "say that again?"
                heard = await ctx.listen(
                    min(left_s, config.repeat_motion_every_s), eyes="determined", clarify=False
                )
                if heard is None:  # nobody guessed for a while: show it again
                    if deadline - ctx.now() > TIME_EPSILON_S:
                        track.repeats += 1
                        await ctx.play_motion(word.motion)
                    continue
            if not heard.understood or not heard.text.strip():
                continue  # a sound we could not understand is not a guess
            if self._is_help_request(heard.text, word):
                action = "reveal" if track.hints else "hint"
                track.help_requests.append(
                    {"text": heard.text, "action": action, "at_ms": track.ms(ctx.now())}
                )
                self._progress["help_requests"] = list(track.help_requests)
                if action == "reveal":  # the hint did not help: tell them and move on
                    return track.done("revealed", "gave_up")
                await self._hint(ctx, word, track, reason="asked")
                await self._act_again(ctx, word)
                continue
            verdict = await self._judge(ctx, word, heard.text)
            track.guesses.append(
                {
                    "text": heard.text,
                    "correct": verdict.correct,
                    "close": verdict.close,
                    "method": verdict.method,
                    "at_ms": track.ms(ctx.now()),
                }
            )
            self._progress["guesses"] = list(track.guesses)
            if verdict.correct:
                return track.done("guessed")
            track.wrong += 1
            if track.wrong >= config.max_wrong_guesses:
                return track.done("revealed", "max_wrong_guesses")
            await self._react_to_guess(ctx, track, close=verdict.close)
            if track.wrong >= config.hint_after_wrong and not track.hints:
                await self._hint(ctx, word, track, reason="wrong_guesses")
            await self._act_again(ctx, word)

    def _is_help_request(self, text: str, word: CrocodileWord) -> bool:
        """ "I don't know" is not a guess, unless it also names the answer ("no idea, a bird?":
        judged as usual; "don't" makes the keyword judge ask the LLM)."""
        named = any(mentions(text, term) for term in (word.word, *word.synonyms))
        return not named and asks_for_help(text, self._config.help_words)

    async def _act_again(self, ctx: GameContext, word: CrocodileWord) -> None:
        """After a reaction or a hint (they ended the acting motion): act again."""
        with ctx.silence(ACTING):
            await ctx.set_eyes("determined")
            await ctx.play_motion(word.motion)

    async def _react_to_guess(self, ctx: GameContext, track: _RoundLog, *, close: bool) -> None:
        """A short fixed line + nod / head shake for every wrong guess (never the word)."""
        kind = "close" if close else "wrong"
        lines = CLOSE_LINES if close else WRONG_LINES
        line = lines[self._said[kind] % len(lines)]
        self._said = {**self._said, kind: self._said[kind] + 1}
        track.reactions.append({"line": line, "after": kind, "at_ms": track.ms(ctx.now())})
        self._progress["reactions"] = list(track.reactions)
        await ctx.say_line(
            line,
            gesture="nod" if close else "shake_head",
            expression="happy" if close else "determined",
        )
        await ctx.wait(self._config.reaction_pause_s)

    async def _hint(
        self, ctx: GameContext, word: CrocodileWord, track: _RoundLog, *, reason: str
    ) -> None:
        """The hint: stand still, "look!" eyes, the word's hint line; then the motion again
        from its start (``_act_again``). The hint text never contains the answer (config)."""
        await ctx.play_motion("idle")
        await ctx.set_eyes("surprised")
        line = HINT_LINE if word.hint else HINT_LINE_NO_TEXT
        track.hints.append({"reason": reason, "line": line, "at_ms": track.ms(ctx.now())})
        if word.hint:
            await ctx.say_line(HINT_LINE, expression="surprised", hint=word.hint)
        else:
            await ctx.say_line(HINT_LINE_NO_TEXT, expression="surprised")
        await ctx.wait(self._config.reaction_pause_s)

    async def _judge(self, ctx: GameContext, word: CrocodileWord, guess: str) -> Verdict:
        correct, close = judge_by_keywords(guess, word)
        if correct and self._config.keyword_shortcut:
            return Verdict(True, False, "keyword")
        await ctx.set_eyes("thinking")
        answer = await ctx.ask_json(
            build_judge_messages(word, guess),
            lambda raw: parse_model(raw, GuessVerdict),
            purpose="guess_judge",
        )
        if answer is None:  # LLM failed: the word lists decide
            return Verdict(correct, close, "keyword_fallback")
        return Verdict(answer.correct, answer.close and not answer.correct, "llm")

    # --- 4. + 5. reveal or celebrate (Pipi may talk again) -------------------------------------

    async def _react(self, ctx: GameContext, word: CrocodileWord, acting: _Acting) -> str | None:
        """Speak the reaction; returns the moment for memory (as Pipi would say it)."""
        answer = word.spoken
        if acting.result == "motion_failed":
            await ctx.say_line("game_motion_failed", expression="sad")
            return None
        if acting.result == "guessed":
            await ctx.set_eyes("happy")
            await ctx.say_line(
                "crocodile_correct", gesture="celebrate", expression="happy", answer=answer
            )
            tries = acting.wrong + 1
            how = "on the first try" if tries == 1 else f"after {tries} tries"
            return f"You guessed that I was {answer} {how}!"
        line = "crocodile_give_up" if acting.reveal_reason == "gave_up" else "crocodile_reveal"
        await ctx.say_line(line, gesture="shrug", expression="surprised", answer=answer)
        return f"You could not guess that I was {answer}, so I had to tell you."
