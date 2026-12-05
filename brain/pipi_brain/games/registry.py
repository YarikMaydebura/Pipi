"""Which games exist, which are built, which can be played right now (docs/GAMES.md §1, §4).

- ``KNOWN_GAMES``: all five games of the design (names, synonyms). Only what is *registered*
  is really built: M4 registers ``crocodile_robot`` and ``quick_draw`` (``games/setup.py``).
  ``staring``, ``rps_arms`` and ``reverse_crocodile`` were added in M6. A known game that is
  not registered is understood ("the blinking game") but never offered.
- ``available(capabilities)``: the registered games whose requirements are met right now, or
  that have a fallback variant. Everything else is hidden from the menu.
- ``match_keyword``: the keyword fallback map of the game menu (used when the LLM fails).
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from types import MappingProxyType

from pipi_brain.games.base import Game, GameInfo

KNOWN_GAMES: tuple[GameInfo, ...] = (
    GameInfo(
        "crocodile_robot",
        "Crocodile",
        ("act", "acting", "charades", "crocodile", "guess", "guessing", "pantomime"),
        frozenset({"motions", "acting_motions"}),
        menu_phrase="Crocodile",
        description="Pipi acts something out without talking and the participant guesses",
    ),
    GameInfo(
        "quick_draw",
        "the quick-draw duel",
        ("duel", "cowboy", "bang", "draw", "shoot", "shooting"),
        frozenset({"bang_detector"}),
        menu_phrase="a duel",
        description="a reaction duel: shout BANG when Pipi's eyes turn green",
    ),
    GameInfo(
        "staring",
        "the staring contest",
        ("stare", "staring", "blink", "blinking", "eyes"),
        frozenset({"camera"}),
        menu_phrase="a staring contest",
        description="the first one to blink loses",
    ),
    GameInfo(
        "rps_arms",
        "rock-paper-scissors",
        ("rock", "paper", "scissor", "scissors", "rps"),
        frozenset({"camera"}),
        menu_phrase="rock-paper-scissors",
        description="rock-paper-scissors shown with the arms",
    ),
    GameInfo(
        "reverse_crocodile",
        "Reverse Crocodile",
        (
            "my turn",
            "i act",
            "i'll act",
            "let me act",
            "you guess",
            "i show",
            "reverse",
            "reverse crocodile",
            "reverse charades",
            "you act i guess",
        ),
        frozenset({"snapshot_camera", "vision_llm"}),  # webcam snapshots + gpt-5-nano vision
        menu_phrase="reverse Crocodile",  # "Okay, reverse Crocodile it is!"
        description="the participant acts something out in front of the webcam and Pipi guesses",
    ),
    GameInfo(
        "just_dance",
        "just dance",
        (
            "just dance",
            "dance",
            "dancing",
            "dance game",
            "dance off",
            "copy me",
            "copy you",
            "copy the dance",
        ),
        frozenset({"motions", "dance_motions"}),  # the robot needs a dance it can really play
        menu_phrase="just dance",
        description="Pipi dances to its own music and the participant copies the moves",
    ),
)

STOP_WORDS: tuple[str, ...] = (
    "stop",
    "no more",
    "done",
    "enough",
    "finished",
    "nothing",
    "no thanks",
    "back to reading",
)


def game_info(game_id: str) -> GameInfo:
    """The catalogue entry of a known game (KeyError for an unknown id)."""
    return next(info for info in KNOWN_GAMES if info.id == game_id)


def contains_phrase(text: str, phrase: str) -> bool:
    """True if ``phrase`` appears in ``text`` as whole words (both compared in lower case)."""
    return re.search(rf"\b{re.escape(phrase.casefold())}\b", text.casefold()) is not None


class GameRegistry:
    def __init__(
        self, known: tuple[GameInfo, ...] = KNOWN_GAMES, *, offered: Sequence[str] | None = None
    ) -> None:
        """``offered``: the game ids Pipi offers, in order (games.yaml ``offered``); None =
        every registered game, in registration order."""
        self._known: dict[str, GameInfo] = {info.id: info for info in known}
        self._games: dict[str, Game] = {}
        self._offered: tuple[str, ...] | None = tuple(offered) if offered is not None else None

    @property
    def offered(self) -> tuple[str, ...]:
        """The ids Pipi may offer (registered or not; ``setup.check_offered`` checks that)."""
        return self._offered if self._offered is not None else tuple(self._games)

    def is_offered(self, game_id: str) -> bool:
        return game_id in self.offered

    @property
    def known(self) -> Mapping[str, GameInfo]:
        return MappingProxyType(self._known)

    @property
    def registered(self) -> tuple[Game, ...]:
        return tuple(self._games.values())

    def info(self, game_id: str) -> GameInfo | None:
        return self._known.get(game_id)

    def register(self, game: Game) -> None:
        """Plug in a built game (it replaces the placeholder of its id)."""
        self._known[game.info.id] = game.info
        self._games[game.info.id] = game

    def implementation(self, game_id: str) -> Game | None:
        return self._games.get(game_id)

    def playable(self, game: Game, capabilities: frozenset[str]) -> bool:
        """Requirements met (or a fallback variant exists) and the game has something left."""
        return game.can_play() and (game.requires <= capabilities or game.has_fallback)

    def offerable(self, game: Game, capabilities: frozenset[str]) -> bool:
        """Offered (games.yaml) AND playable right now."""
        return self.is_offered(game.id) and self.playable(game, capabilities)

    def available(self, capabilities: frozenset[str]) -> tuple[Game, ...]:
        """The games Pipi may offer right now, in the order of ``offered``."""
        games = (self._games.get(game_id) for game_id in self.offered)
        return tuple(game for game in games if game and self.playable(game, capabilities))

    def match_keyword(self, text: str) -> str | None:
        """Game id mentioned in ``text`` (most specific match first), or None."""
        # "I act" / "my turn" means reverse_crocodile, even though "act" is a crocodile word.
        ordered = sorted(self._known.values(), key=lambda info: info.id != "reverse_crocodile")
        for info in ordered:
            if any(contains_phrase(text, word) for word in info.synonyms):
                return info.id
        return None

    @staticmethod
    def wants_stop(text: str) -> bool:
        return any(contains_phrase(text, word) for word in STOP_WORDS)
