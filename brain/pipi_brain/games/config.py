"""``config/games.yaml``: every tunable value of the games (docs/GAMES.md §6), validated.

Unknown keys and impossible values are errors, so a typo stops the brain at startup instead
of surprising us in the middle of a session.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from pipi_brain.config import ConfigError, read_yaml

Range = tuple[float, float]
Name = Annotated[str, Field(pattern=r"^[a-z0-9_]{1,64}$")]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


def _check_range(name: str, value: Range) -> None:
    low, high = value
    if low < 0 or high < low:
        raise ValueError(f"{name} must be [min, max] with 0 <= min <= max, got {list(value)}")


def names_term(text: str, term: str) -> bool:
    """True if ``text`` contains ``term`` as whole words (a plural "s" / "es" is fine)."""
    return re.search(rf"\b{re.escape(term.casefold())}(?:s|es)?\b", text.casefold()) is not None


class CrocodileWord(_Strict):
    word: str = Field(min_length=1, max_length=40)
    motion: Name  # a name from motions.yaml
    synonyms: tuple[str, ...] = ()  # also correct
    close: tuple[str, ...] = ()  # nearly right: encouraging nod
    say: str | None = None  # how Pipi names it; default "a <word>"
    # Spoken while the robot is still acting (crocodile_hint line): must NOT give the answer.
    hint: str | None = Field(default=None, min_length=1, max_length=80)

    @model_validator(mode="after")
    def _hint_keeps_the_secret(self) -> CrocodileWord:
        if self.hint is None:
            return self
        told = [term for term in (self.word, *self.synonyms) if names_term(self.hint, term)]
        if told:
            raise ValueError(
                f"the hint of {self.word!r} gives the answer away ({', '.join(told)}): "
                f"{self.hint!r}"
            )
        return self

    @property
    def spoken(self) -> str:
        if self.say:
            return self.say
        article = "an" if self.word[:1].lower() in "aeiou" else "a"
        return f"{article} {self.word}"


class CrocodileConfig(_Strict):
    rounds_study: int = Field(ge=1, le=10)
    rounds_demo: int = Field(ge=1, le=10)
    round_timeout_s: float = Field(gt=0)
    hint_after_wrong: int = Field(ge=1)
    max_wrong_guesses: int = Field(ge=1)
    repeat_motion_every_s: float = Field(gt=0)
    reaction_pause_s: float = Field(ge=0)
    llm_picks_word: bool
    keyword_shortcut: bool
    # "I don't know", "hint", ...: not a guess. 1st time -> the hint, 2nd time -> the reveal
    help_words: tuple[str, ...] = Field(min_length=1)
    words: tuple[CrocodileWord, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _consistent(self) -> CrocodileConfig:
        names = [word.word.casefold() for word in self.words]
        duplicates = sorted({name for name in names if names.count(name) > 1})
        if duplicates:
            raise ValueError(f"crocodile words must be unique; twice: {', '.join(duplicates)}")
        if self.hint_after_wrong > self.max_wrong_guesses:
            raise ValueError("hint_after_wrong must not be larger than max_wrong_guesses")
        return self

    def rounds_for(self, mode: str) -> int:
        return self.rounds_demo if mode == "demo" else self.rounds_study


class QuickDrawConfig(_Strict):
    rounds: int = Field(ge=1, le=9)
    delay_range_s: Range
    robot_reaction_ms: Range
    robot_win_chance: float = Field(ge=0, le=1)
    give_up_s: float = Field(gt=0)
    bang_threshold_db: float = Field(lt=0, ge=-100)
    go_blank_ms: float = Field(default=300, ge=0, le=2000)
    noise_window_ms: float = Field(ge=0)
    slow_motion_robot_ms: Range
    slow_motion_give_up_s: float = Field(gt=0)
    bang_words: tuple[str, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _ranges(self) -> QuickDrawConfig:
        _check_range("delay_range_s", self.delay_range_s)
        _check_range("robot_reaction_ms", self.robot_reaction_ms)
        _check_range("slow_motion_robot_ms", self.slow_motion_robot_ms)
        if self.rounds % 2 == 0:
            raise ValueError("quick_draw.rounds must be odd (best of 3, 5, ...)")
        return self

    @property
    def wins_needed(self) -> int:
        return self.rounds // 2 + 1


class ReverseCrocodileConfig(_Strict):
    """reverse_crocodile: the participant acts, Pipi guesses from webcam snapshots."""

    rounds: int = Field(ge=1, le=10)
    snapshot_every_s: float = Field(gt=0, le=30)  # one webcam frame this often
    first_snapshot_s: float = Field(ge=0, le=30)  # after "go": time to start acting
    confidence_threshold: float = Field(ge=0, le=1)  # say a guess this sure at once ...
    frames_per_guess: int = Field(ge=1, le=20)  # ... or the best one after this many frames
    max_guesses: int = Field(ge=1, le=10)  # spoken guesses per round
    max_round_s: float = Field(gt=0, le=600)  # then "You got me! What was it?"
    answer_s: float = Field(gt=0, le=60)  # waiting for yes / no (and for "what was it?")
    vision_timeout_s: float = Field(gt=0, le=60)  # one snapshot + one gpt-5-nano call
    max_failures: int = Field(ge=1, le=10)  # failed vision calls in a row -> the game ends
    image_long_side_px: int = Field(ge=64, le=2048)  # downscaled in memory, never stored
    jpeg_quality: int = Field(ge=10, le=95)
    image_detail: Literal["low", "high", "auto"]  # OpenAI image detail: low = fast + cheap
    reasoning_effort: Literal["minimal", "low", "medium", "high"]
    max_output_tokens: int = Field(ge=64, le=8000)  # includes the model's reasoning tokens
    prompt_file: str = Field(min_length=1)  # relative to the folder of games.yaml
    yes_words: tuple[str, ...] = Field(min_length=1)
    no_words: tuple[str, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _consistent(self) -> ReverseCrocodileConfig:
        both = {word.casefold() for word in self.yes_words} & {
            word.casefold() for word in self.no_words
        }
        if both:
            raise ValueError(f"words in both yes_words and no_words: {', '.join(sorted(both))}")
        return self


# --- M6 games ------------------------------------------------------------------------------


class StaringConfig(_Strict):
    robot_loses_after_s: Range
    min_fps_for_detect: float = Field(gt=0)


class RpsArmsConfig(_Strict):
    rounds: int = Field(ge=1, le=9)  # best of N (odd)
    mode: Literal["camera", "voice"]  # camera mode is not built yet: plays by voice
    answer_s: float = Field(gt=0, le=60)  # silence after "Shoot!" -> the round does not count
    choice_words: dict[Literal["rock", "paper", "scissors"], list[str]]  # what counts as said


class JustDanceConfig(_Strict):
    """just_dance: Pipi dances, the participant copies. Nobody is scored (play-along)."""

    rounds_study: int = Field(ge=1, le=5)
    rounds_demo: int = Field(ge=1, le=9)
    copy_s: float = Field(gt=0, le=60)  # how long the participant has to copy
    dance_along: bool  # replay the dance while they copy, so there is something to mirror
    count_in_s: float = Field(ge=0, le=10)  # pause between "now you!" and the replay
    dances: tuple[Name, ...] = Field(min_length=1)  # motion names from motions.yaml


class PlayIntentConfig(_Strict):
    """CHAT: does the participant want to play now? (docs/GAMES.md §4, "Play intent")."""

    words: tuple[str, ...] = Field(min_length=1)  # any of these = yes, at once (no LLM)
    maybe_words: tuple[str, ...] = ()  # only these -> ask the LLM (game intent check)
    llm_check: bool  # false = keywords only


class GamesConfig(_Strict):
    good_sport: bool
    between_rounds_s: float = Field(ge=0, le=30)
    llm_timeout_s: float = Field(gt=0)
    llm_retries: int = Field(ge=0, le=3)
    # The games Pipi OFFERS (CHAT choice, menu, "another game"), in this order. Other built
    # games stay registered (WoZ start_game still works) but are never offered.
    offered: tuple[Name, ...] = Field(min_length=1)
    play_intent: PlayIntentConfig
    crocodile: CrocodileConfig
    quick_draw: QuickDrawConfig
    reverse_crocodile: ReverseCrocodileConfig
    staring: StaringConfig
    rps_arms: RpsArmsConfig
    just_dance: JustDanceConfig

    @model_validator(mode="after")
    def _offered_once(self) -> GamesConfig:
        twice = sorted({game for game in self.offered if self.offered.count(game) > 1})
        if twice:
            raise ValueError(f"offered lists a game twice: {', '.join(twice)}")
        return self


def load_games_config(path: Path) -> GamesConfig:
    """Read and validate games.yaml. Raises ConfigError with a readable message."""
    try:
        return GamesConfig.model_validate(read_yaml(path))
    except ValidationError as exc:
        raise ConfigError(f"Invalid games config in {path}:\n{exc}") from exc
