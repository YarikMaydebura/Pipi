"""Just Dance (docs/GAMES.md): "I dance, you copy me".

The dances are real-robot moves (motions.yaml group ``dance``, ``fake_robot: null``), so the
harness body cannot play them as they are. ``dancing_table`` lends the fake robot the same
dance names, which is exactly what the real Alpha Mini does, and the game then runs on it.

What these tests pin down: the round is a play-along (nobody is scored), the robot is silent
while it dances, the same dance is replayed for the participant to mirror, each dance is used
once per session, and a body without a dance never gets offered the game.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from pipi_brain.config import LoadedConfig, read_yaml
from pipi_brain.dialogue.content import DialogueContent
from pipi_brain.games.motions import MotionEntry, MotionLibrary
from pipi_brain.games.setup import GameSetup, build_registry, load_game_setup

from .session_harness import GameTable, make_game_table

GAME = "just_dance"
DANCES = ("dance_dab", "dance_disco", "dance_chicken")
Fixtures = tuple[LoadedConfig, DialogueContent, Path]


@pytest.fixture
def fx(dev_config: LoadedConfig, dialogue_content: DialogueContent, tmp_path: Path) -> Fixtures:
    return dev_config, dialogue_content, tmp_path


def dancing_motions(loaded: LoadedConfig) -> MotionLibrary:
    """The real library, but the fake robot can play the dances (as the Alpha Mini can)."""
    raw = read_yaml(loaded.app.games.motions_file)["motions"]
    entries = {str(name): MotionEntry.model_validate(fields) for name, fields in raw.items()}
    for dance in DANCES:
        entries[dance] = entries[dance].model_copy(update={"fake_robot": dance})
    return MotionLibrary(entries)


async def dancing_table(fx: Fixtures, **kw: Any) -> GameTable:
    loaded, content, tmp_path = fx
    table = await make_game_table(loaded, content, tmp_path, **kw)
    base = load_game_setup(loaded.app.games)
    config = base.config.model_copy(update={"between_rounds_s": 0})
    setup = GameSetup(config, dancing_motions(loaded), build_registry(config))
    table.s.ctl.ctx.games = setup
    table.ctx.config = setup.config
    table.s.ctl.registry = setup.registry
    return table


def motions_played(table: GameTable) -> list[object]:
    return [arg for _, arg in table.robot_did("motion")]


async def test_the_robot_dances_and_the_participant_copies(fx: Fixtures) -> None:
    table = await dancing_table(fx)

    outcome = await table.play(GAME)

    rounds = table.rounds()
    assert outcome.result == "completed" and len(rounds) == 1
    played = rounds[0]
    assert played["result"] == "danced"
    assert played["inputs"]["dance"] in DANCES
    assert played["inputs"]["danced_along"] is True
    lines = table.s.pipi_lines()
    assert "just_dance_rules" in lines
    assert "just_dance_watch" in lines
    assert "just_dance_copy" in lines


async def test_nobody_is_scored(fx: Fixtures) -> None:
    """Play-along by design: no winner, and no vision or LLM call can mis-judge a child."""
    table = await dancing_table(fx)

    await table.play(GAME)

    played = table.rounds()[0]
    assert played["winner"] is None
    assert table.s.blink is None  # the webcam is never opened
    assert table.s.data("vision_guess") == []


async def test_pipi_is_silent_while_it_dances(fx: Fixtures) -> None:
    table = await dancing_table(fx)

    await table.play(GAME)

    lines = table.s.pipi_lines()
    watch, copy = lines.index("just_dance_watch"), lines.index("just_dance_copy")
    assert copy == watch + 1  # nothing said while the robot is dancing
    assert table.s.data("game_rule_blocked") == []


async def test_the_dance_is_replayed_so_there_is_something_to_mirror(fx: Fixtures) -> None:
    table = await dancing_table(fx)

    await table.play(GAME)

    dance = table.rounds()[0]["inputs"]["dance"]
    assert motions_played(table).count(dance) == 2  # once to watch, once to copy
    assert "celebrate" in motions_played(table)


async def test_each_dance_is_used_once_per_session(fx: Fixtures) -> None:
    table = await dancing_table(fx)
    game = table.s.ctl.registry.implementation(GAME)
    assert game is not None

    used = []
    for _ in DANCES:
        assert game.can_play()
        await table.play(GAME)
        used.append(table.rounds()[-1]["inputs"]["dance"])

    assert sorted(used) == sorted(DANCES)  # every dance, none twice
    assert not game.can_play()  # nothing left: the menu stops offering it


async def test_a_body_without_a_dance_is_never_offered_the_game(fx: Fixtures) -> None:
    """The plain fake robot has no dance clip, so `dance_motions` is missing."""
    loaded, content, tmp_path = fx
    table = await make_game_table(loaded, content, tmp_path)

    assert "dance_motions" not in table.ctx.capabilities
    game = table.s.ctl.registry.implementation(GAME)
    assert game is not None
    assert not table.s.ctl.registry.playable(game, table.ctx.capabilities)
