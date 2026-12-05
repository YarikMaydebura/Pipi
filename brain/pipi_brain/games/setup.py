"""Everything the session needs for games, loaded and checked once at startup.

``load_game_setup`` reads ``games.yaml`` and ``motions.yaml``, builds the registry with the
games that are really built and checks that every motion a game uses exists in the motion
library. It also reads the vision prompt of Reverse Crocodile (``reverse_crocodile.prompt_file``,
relative to the folder of games.yaml). A problem raises ``ConfigError`` before the session
starts, never in the middle of a game.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from pipi_brain.config import ConfigError, GamesFilesConfig, SessionConfig
from pipi_brain.games.config import GamesConfig, load_games_config
from pipi_brain.games.crocodile import CrocodileRobot
from pipi_brain.games.just_dance import JustDance
from pipi_brain.games.motions import MotionLibrary, load_motions
from pipi_brain.games.quick_draw import QuickDraw
from pipi_brain.games.registry import GameRegistry
from pipi_brain.games.reverse_crocodile import ReverseCrocodile
from pipi_brain.games.rps import RockPaperScissors
from pipi_brain.games.staring import Staring

# The repo's config/ folder: where games.yaml lives unless a config says otherwise.
DEFAULT_CONFIG_DIR = Path(__file__).resolve().parents[3] / "config"


@dataclass(frozen=True)
class GameSetup:
    config: GamesConfig
    motions: MotionLibrary
    registry: GameRegistry


def read_prompt(config_dir: Path, relative: str) -> str:
    """A prompt text file next to games.yaml. Raises ConfigError if missing or empty."""
    path = config_dir / relative
    try:
        text = path.read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise ConfigError(f"Prompt file not found: {path}") from exc
    if not text:
        raise ConfigError(f"Prompt file is empty: {path}")
    return text


def build_registry(config: GamesConfig, config_dir: Path = DEFAULT_CONFIG_DIR) -> GameRegistry:
    """A fresh registry (games keep per-session state, e.g. the words already acted).

    ``config_dir``: the folder of games.yaml (prompt files are relative to it).
    """
    vision_prompt = read_prompt(config_dir, config.reverse_crocodile.prompt_file)
    registry = GameRegistry(offered=config.offered)
    registry.register(CrocodileRobot(config.crocodile))
    registry.register(QuickDraw(config.quick_draw))
    registry.register(Staring(config.staring))
    registry.register(RockPaperScissors(config.rps_arms))
    registry.register(ReverseCrocodile(config.reverse_crocodile, vision_prompt))
    registry.register(JustDance(config.just_dance))
    return registry


def check_motions(registry: GameRegistry, motions: MotionLibrary) -> None:
    """Every motion a registered game uses must be a canonical name in motions.yaml."""
    problems = [
        f"{game.id}: {', '.join(unknown)}"
        for game in registry.registered
        if (unknown := motions.unknown(game.motions()))
    ]
    if problems:
        raise ConfigError(
            "Motions used by games but missing from motions.yaml -> " + "; ".join(problems)
        )


def check_offered(registry: GameRegistry) -> None:
    """Every game in games.yaml ``offered`` must be built (registered above)."""
    unbuilt = [game_id for game_id in registry.offered if registry.implementation(game_id) is None]
    if unbuilt:
        built = ", ".join(game.id for game in registry.registered)
        raise ConfigError(
            f"games.yaml offered names games that are not built: {', '.join(unbuilt)} "
            f"(built: {built})"
        )


def check_session(setup: GameSetup, session: SessionConfig) -> None:
    """``session.default_game`` / ``first_game`` must name games that are built, and the
    default game (no clear choice in the menu) must be one Pipi offers."""
    if session.default_game not in setup.registry.offered:
        offered = ", ".join(setup.registry.offered)
        raise ConfigError(
            f"session.default_game is {session.default_game!r}, but games.yaml offers only: "
            f"{offered}"
        )
    for key, game_id in (
        ("default_game", session.default_game),
        ("first_game", session.first_game),
    ):
        if game_id is not None and setup.registry.implementation(game_id) is None:
            built = ", ".join(game.id for game in setup.registry.registered)
            raise ConfigError(f"session.{key} is {game_id!r}, but only these are built: {built}")


def load_game_setup(files: GamesFilesConfig) -> GameSetup:
    """Read games.yaml + motions.yaml and build the registry. Raises ConfigError."""
    config = load_games_config(files.games_file)
    motions = load_motions(files.motions_file)
    registry = build_registry(config, files.games_file.parent)
    check_offered(registry)
    check_motions(registry, motions)
    return GameSetup(config, motions, registry)
