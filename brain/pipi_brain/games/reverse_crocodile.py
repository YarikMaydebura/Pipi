"""Reverse Crocodile, "you act, I guess" (docs/GAMES.md §3.5): Pipi guesses from the webcam.

One round, in plain words:
1. "Think of something and act it out, no talking!" (rules, once per game), then
   "Three, two, one... go!".
2. Watching: after ``first_snapshot_s`` and then every ``snapshot_every_s``, ONE webcam frame
   is downscaled to a small JPEG (in memory only) and sent to gpt-5-nano together with the
   earlier guesses and the guesses the participant already rejected. The model answers
   ``{"guess", "confidence"}``. A slow call simply delays the next snapshot.
3. Pipi says a guess when one is at least ``confidence_threshold`` sure, or the best guess so
   far after ``frames_per_guess`` snapshots ("Are you... swimming?"). A rejected guess is
   never said again (the model is told, and the code checks it too).
4. The participant says yes or no (``yes_words`` / ``no_words``). Yes -> celebrate. No ->
   "Hmm... keep going!" and Pipi keeps watching. Unclear -> one "yes or no?", then it counts
   as a no.
5. After ``max_guesses`` guesses or ``max_round_s``: "You got me! What was it?" -> the answer
   is logged (``game_round.inputs.answer``).

Robustness: every snapshot + model call has ONE timeout (``vision_timeout_s``) and is logged
as a ``vision_guess`` event (latency, guess, confidence, error; NEVER the image). After
``max_failures`` failed calls in a row the round ends with a short line, ``game_fallback`` is
logged and the game is not offered again in this session. Without the webcam or the model
(``--no-camera``, no vision extra, offline session) the game is never offered.
"""

from __future__ import annotations

import asyncio
import contextlib
import re
import statistics
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, field_validator

from pipi_brain.dialogue.schemas import InvalidModelOutput, parse_model
from pipi_brain.games.base import Game, GameContext, RoundResult
from pipi_brain.games.config import ReverseCrocodileConfig
from pipi_brain.games.registry import contains_phrase, game_info
from pipi_brain.resilience import timed_call
from pipi_brain.vision.snapshots import SnapshotCamera
from pipi_brain.vision.vision_model import VisionModel

GAME_ID = "reverse_crocodile"
MOTIONS = frozenset({"excited", "think", "celebrate", "shrug", "sad"})
GUESS_LINES = ("reverse_croc_guess_1", "reverse_croc_guess_2", "reverse_croc_guess_3")
UNSURE_LINE = "reverse_croc_guess_unsure"
MAX_GUESS_WORDS = 5
MAX_GUESS_CHARS = 40
MAX_PREVIOUS_SENT = 8  # earlier guesses of this round sent to the model
TIME_EPSILON_S = 1e-3
ARTICLES = ("a ", "an ", "the ", "some ")

Answer = Literal["yes", "no", "unclear"]
EndReason = Literal["guessed", "max_guesses", "timeout", "vision_failed"]


class VisionGuess(BaseModel):
    """The model's JSON. ``guess`` is cleaned (spoken by TTS); ``confidence`` kept in 0..1."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    guess: str = ""
    confidence: float = 0.0

    @field_validator("guess", mode="before")
    @classmethod
    def _clean(cls, value: Any) -> str:
        return clean_guess(value) if isinstance(value, str) else ""

    @field_validator("confidence", mode="before")
    @classmethod
    def _clamp(cls, value: Any) -> float:
        try:
            number = float(value)
        except (TypeError, ValueError):
            return 0.0
        return min(1.0, max(0.0, number)) if number == number else 0.0  # NaN -> 0


def clean_guess(text: str) -> str:
    """A short, speakable noun phrase: letters, digits, spaces, ' and -; at most 5 words."""
    words = re.sub(r"[^\w\s'\-]", " ", text).replace("_", " ").split()
    return " ".join(words[:MAX_GUESS_WORDS])[:MAX_GUESS_CHARS].strip().casefold()


def parse_vision_guess(raw: str) -> VisionGuess:
    """The model's text as a VisionGuess, or raise InvalidModelOutput."""
    return parse_model(raw, VisionGuess)


def guess_key(guess: str) -> str:
    """For comparing guesses: no article, no plural s, no punctuation ("a cat" == "cats")."""
    text = re.sub(r"[^\w]", "", _without_article(guess))
    return text[:-1] if text.endswith("s") and len(text) > 3 else text


def _without_article(text: str) -> str:
    text = text.casefold().strip()
    for article in ARTICLES:
        if text.startswith(article):
            return text[len(article) :]
    return text


def is_rejected(guess: str, rejected: Sequence[str]) -> bool:
    """Same as a rejected guess, or a rejected guess plus words ("robot dancing" after
    "dancing" was rejected: measured with gpt-5-nano, Nov 29)."""
    key = guess_key(guess)
    return any(
        key == guess_key(old) or contains_phrase(guess, _without_article(old))
        for old in rejected
        if old.strip()
    )


def answer_kind(text: str, yes_words: Sequence[str], no_words: Sequence[str]) -> Answer:
    """yes / no / unclear by whole-word keywords. A "no" word wins ("yes... no, wait")."""
    if any(contains_phrase(text, word) for word in no_words) or re.search(
        r"n't\b", text.casefold()
    ):
        return "no"
    if any(contains_phrase(text, word) for word in yes_words):
        return "yes"
    return "unclear"


def build_vision_text(frame: int, previous: Sequence[str], rejected: Sequence[str]) -> str:
    """The text that goes with the image (the system prompt is config/prompts/...)."""
    earlier = ", ".join(previous[-MAX_PREVIOUS_SENT:]) or "(none)"
    wrong = ", ".join(rejected) or "(none)"
    return (
        f"Snapshot {frame} of this round.\n"
        f"Your earlier guesses this round: {earlier}\n"
        f"Rejected guesses (wrong, never repeat them): {wrong}\n"
        "What is being acted out?"
    )


@dataclass(frozen=True)
class _Look:
    """One snapshot + model call (what is logged as ``vision_guess``; never the image)."""

    frame: int
    latency_ms: int
    guess: str = ""
    confidence: float = 0.0
    error: str | None = None
    timed_out: bool = False
    repeat: bool = False  # the model repeated a rejected guess: ignored

    @property
    def ok(self) -> bool:
        return self.error is None


@dataclass
class _Watch:
    """What happened while Pipi watched (one round)."""

    started: float
    guesses: list[dict[str, Any]] = field(default_factory=list)
    rejected: list[str] = field(default_factory=list)
    previous: list[str] = field(default_factory=list)
    frames: int = 0
    failed_frames: int = 0
    latencies_ms: list[int] = field(default_factory=list)
    end: EndReason = "timeout"
    error: str | None = None
    ended: float | None = None  # when the watching ended (session clock)


class ReverseCrocodile(Game):
    info = game_info(GAME_ID)

    def __init__(self, config: ReverseCrocodileConfig, prompt: str) -> None:
        self._config = config
        self._prompt = prompt
        self.max_rounds = config.rounds
        self._broken: str | None = None  # the vision failed in this session: not offered again
        self._progress: dict[str, Any] = {}

    @property
    def variant(self) -> str:
        return "vision"

    def motions(self) -> frozenset[str]:
        return MOTIONS

    def can_play(self) -> bool:
        return self._broken is None

    def rounds(self, mode: str) -> int:
        return self._config.rounds

    def start(self, ctx: GameContext) -> None:
        self._progress = {}

    def progress(self) -> dict[str, Any]:
        return dict(self._progress)

    async def fallback_mode(self, ctx: GameContext) -> bool:
        """No webcam or no model: there is no simpler variant (logged, then "not now")."""
        missing = sorted(self.requires - ctx.capabilities)
        ctx.log(
            "game_fallback",
            {
                "game": self.id,
                "from": "vision",
                "to": "none",
                "reason": f"missing: {', '.join(missing)}",
            },
        )
        return False

    async def explain(self, ctx: GameContext) -> None:
        await ctx.say_line("reverse_croc_rules", gesture="excited", expression="happy")

    async def play_round(self, ctx: GameContext, round_no: int) -> RoundResult:
        camera, model = ctx.snapshot_camera, ctx.vision_model
        try:
            intro = "reverse_croc_go" if round_no == 1 else "reverse_croc_next"
            await ctx.say_line(intro, expression="determined")
            watch = _Watch(started=ctx.now())
            self._progress = {"round": round_no}
            if camera is None or model is None:
                watch.end, watch.error = "vision_failed", "no camera or no vision model"
            else:
                await self._watch(ctx, camera, model, round_no, watch)
            watch.ended = ctx.now()
            return await self._react(ctx, watch)
        finally:
            if camera is not None:
                with contextlib.suppress(Exception):
                    await asyncio.shield(camera.close())

    # --- watching ------------------------------------------------------------------------------

    async def _watch(
        self,
        ctx: GameContext,
        camera: SnapshotCamera,
        model: VisionModel,
        round_no: int,
        watch: _Watch,
    ) -> None:
        config = self._config
        deadline = watch.started + config.max_round_s
        next_at = watch.started + config.first_snapshot_s
        failures = 0
        best: _Look | None = None  # the best guess since the last spoken one
        since_said = 0
        await ctx.set_eyes("thinking")
        while True:
            if len(watch.guesses) >= config.max_guesses:
                watch.end = "max_guesses"
                return
            await ctx.wait(max(0.0, min(next_at, deadline) - ctx.now()))
            if deadline - ctx.now() <= TIME_EPSILON_S:
                watch.end = "timeout"
                return
            next_at = ctx.now() + config.snapshot_every_s
            look = await self._look(ctx, camera, model, round_no, watch)
            if not look.ok:
                failures += 1
                if failures >= config.max_failures:
                    watch.end, watch.error = "vision_failed", look.error
                    return
                continue
            failures = 0
            since_said += 1
            if look.guess and not look.repeat:
                watch.previous.append(look.guess)
                if best is None or look.confidence > best.confidence:
                    best = look
            sure = best is not None and best.confidence >= config.confidence_threshold
            if best is None or not (sure or since_said >= config.frames_per_guess):
                continue
            if await self._ask(ctx, best, watch) == "yes":
                watch.end = "guessed"
                return
            watch.rejected.append(best.guess)
            best, since_said = None, 0
            await ctx.say_line("reverse_croc_wrong", gesture="think", expression="thinking")
            await ctx.set_eyes("thinking")
            next_at = ctx.now()  # they are still acting: look again right away

    async def _look(
        self,
        ctx: GameContext,
        camera: SnapshotCamera,
        model: VisionModel,
        round_no: int,
        watch: _Watch,
    ) -> _Look:
        """One snapshot + one model call under ONE timeout. The image never leaves ``call``."""
        watch.frames += 1
        frame = watch.frames
        text = build_vision_text(frame, watch.previous, watch.rejected)

        async def call() -> str:
            image = await camera.snapshot()  # JPEG bytes, memory only
            return await model.complete_json(self._prompt, text, image)

        outcome = await timed_call(call, self._config.vision_timeout_s)
        look = _Look(frame, outcome.elapsed_ms, error=outcome.error, timed_out=outcome.timed_out)
        if outcome.ok:
            try:
                parsed = parse_vision_guess(outcome.value or "")
            except InvalidModelOutput as exc:
                look = _Look(frame, outcome.elapsed_ms, error=f"invalid output: {exc}")
            else:
                repeat = bool(parsed.guess) and is_rejected(parsed.guess, watch.rejected)
                look = _Look(
                    frame, outcome.elapsed_ms, parsed.guess, parsed.confidence, repeat=repeat
                )
        if look.ok:
            watch.latencies_ms.append(look.latency_ms)
        else:
            watch.failed_frames += 1
        ctx.log(
            "vision_guess",
            {
                "game": self.id,
                "round": round_no,
                "frame": frame,
                "ok": look.ok,
                "guess": look.guess,
                "confidence": round(look.confidence, 3),
                "repeat": look.repeat,
                "latency_ms": look.latency_ms,
                "timed_out": look.timed_out,
                "error": look.error,
            },
        )
        self._progress.update(frames=watch.frames, rejected=list(watch.rejected))
        return look

    async def _ask(self, ctx: GameContext, look: _Look, watch: _Watch) -> Answer:
        """Say the guess and get yes / no (one "yes or no?" if unclear; then it is a no)."""
        config = self._config
        sure = look.confidence >= config.confidence_threshold
        line = GUESS_LINES[len(watch.guesses) % len(GUESS_LINES)] if sure else UNSURE_LINE
        gesture = "excited" if sure else "think"
        at_ms = round((ctx.now() - watch.started) * 1000)
        await ctx.say_line(line, gesture=gesture, expression="surprised", guess=look.guess)
        answer, heard = await self._hear_answer(ctx)
        if answer == "unclear":
            await ctx.say_line("reverse_croc_yes_or_no", expression="thinking")
            answer, again = await self._hear_answer(ctx)
            heard = again or heard
        watch.guesses.append(
            {
                "guess": look.guess,
                "confidence": round(look.confidence, 3),
                "frame": look.frame,
                "answer": answer,
                "heard": heard,
                "at_ms": at_ms,
            }
        )
        self._progress["guesses"] = list(watch.guesses)
        return answer

    async def _hear_answer(self, ctx: GameContext) -> tuple[Answer, str | None]:
        heard = await ctx.listen(self._config.answer_s, clarify=False)
        if heard is None or not heard.understood or not heard.text.strip():
            return "unclear", None
        kind = answer_kind(heard.text, self._config.yes_words, self._config.no_words)
        return kind, heard.text

    # --- the end of a round --------------------------------------------------------------------

    async def _react(self, ctx: GameContext, watch: _Watch) -> RoundResult:
        if watch.end == "guessed":
            guess = watch.guesses[-1]["guess"]
            await ctx.set_eyes("happy")
            await ctx.say_line(
                "reverse_croc_correct", gesture="celebrate", expression="happy", guess=guess
            )
            return self._result(ctx, watch, None, f"You acted out {guess} and I guessed it!")
        if watch.end == "vision_failed":
            self._broken = watch.error or "vision failed"
            ctx.log(
                "game_fallback",
                {"game": self.id, "from": "vision", "to": "none", "reason": self._broken},
            )
            ctx.note(f"reverse crocodile: vision failed ({self._broken}); not offered again")
            await ctx.say_line("reverse_croc_vision_failed", gesture="sad", expression="sad")
        else:
            await ctx.say_line("reverse_croc_give_up", gesture="shrug", expression="surprised")
        heard = await ctx.listen(self._config.answer_s, clarify=False)
        answer = heard.text if heard is not None and heard.understood and heard.text else None
        line = "reverse_croc_answer_thanks" if answer else "reverse_croc_no_answer"
        await ctx.say_line(line, expression="happy")
        memory = None if watch.end == "vision_failed" else "You acted something I could not guess!"
        return self._result(ctx, watch, answer, memory)

    def _result(
        self, ctx: GameContext, watch: _Watch, answer: str | None, memory: str | None
    ) -> RoundResult:
        failed = watch.end == "vision_failed"
        latencies = watch.latencies_ms
        return RoundResult(
            result={"guessed": "guessed", "vision_failed": "vision_failed"}.get(
                watch.end, "revealed"
            ),
            winner=None if failed else ("robot" if watch.end == "guessed" else "participant"),
            inputs={
                "guesses": list(watch.guesses),
                "rejected": list(watch.rejected),
                "frames": watch.frames,
                "failed_frames": watch.failed_frames,
                "end_reason": watch.end,
                "answer": answer,
                "error": watch.error,
            },
            timings={
                "watch_ms": round(((watch.ended or ctx.now()) - watch.started) * 1000),
                "vision_median_ms": round(statistics.median(latencies)) if latencies else None,
                "vision_max_ms": max(latencies) if latencies else None,
            },
            fallback="no_vision" if failed else None,
            memory=memory,
            abort=failed,
        )
