"""Reverse Crocodile ("you act, I guess"): Pipi guesses from webcam snapshots.

Played on the real session game context with a fake webcam (``FakeSnapshotCamera``), a fake
gpt-5-nano with image input (``FakeVisionModel``), typed answers and virtual time. With the
test config Pipi takes a snapshot at 2 s, 5 s, 8 s ... after "go".
"""

from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any

import pytest

from pipi_brain.config import ConfigError, LoadedConfig
from pipi_brain.dialogue.content import DialogueContent
from pipi_brain.fakes import FAKE_JPEG, FakeSnapshotCamera, FakeVisionModel
from pipi_brain.games.reverse_crocodile import (
    answer_kind,
    build_vision_text,
    clean_guess,
    guess_key,
    is_rejected,
    parse_vision_guess,
)
from pipi_brain.games.setup import GameSetup, build_registry, load_game_setup, read_prompt
from pipi_brain.phases.game_context import capabilities
from pipi_brain.vision.snapshots import SnapshotError

from .conftest import CONFIG_DIR
from .session_harness import GameTable, make_game_table

Fixtures = tuple[LoadedConfig, DialogueContent, Path]
GAME = "reverse_crocodile"
YES = ("yes", "yeah", "correct", "right", "that's it")
NO = ("no", "nope", "wrong", "not")


@pytest.fixture
def fx(dev_config: LoadedConfig, dialogue_content: DialogueContent, tmp_path: Path) -> Fixtures:
    return dev_config, dialogue_content, tmp_path


def seen(guess: str, confidence: float) -> str:
    return json.dumps({"guess": guess, "confidence": confidence})


def setup_with(loaded: LoadedConfig, **values: Any) -> GameSetup:
    """The real games.yaml with some reverse_crocodile values replaced (one round unless said)."""
    base = load_game_setup(loaded.app.games)
    settings = base.config.reverse_crocodile.model_copy(update={"rounds": 1, **values})
    config = base.config.model_copy(update={"reverse_crocodile": settings, "between_rounds_s": 0})
    return GameSetup(config, base.motions, build_registry(config, CONFIG_DIR))


async def table_for(
    fx: Fixtures,
    *,
    answers: list[object] | None = None,
    camera: FakeSnapshotCamera | None = None,
    model: FakeVisionModel | None = None,
    with_vision: bool = True,
    settings: dict[str, Any] | None = None,
    **kw: Any,
) -> GameTable:
    loaded, content, tmp_path = fx
    table = await make_game_table(loaded, content, tmp_path, **kw)
    setup = setup_with(loaded, **(settings or {}))
    ctx = table.s.ctl.ctx
    ctx.games = setup
    table.ctx.config = setup.config
    table.s.ctl.registry = setup.registry
    if with_vision:
        ctx.snapshot_camera = camera or FakeSnapshotCamera()
        ctx.vision_model = model or FakeVisionModel(list(answers or []))
    return table


def the_round(table: GameTable) -> dict[str, Any]:
    rounds = table.rounds()
    assert len(rounds) == 1
    return rounds[0]


def model_of(table: GameTable) -> FakeVisionModel:
    model = table.s.ctl.ctx.vision_model
    assert isinstance(model, FakeVisionModel)
    return model


def camera_of(table: GameTable) -> FakeSnapshotCamera:
    camera = table.s.ctl.ctx.snapshot_camera
    assert isinstance(camera, FakeSnapshotCamera)
    return camera


def motions(table: GameTable) -> list[object]:
    return [arg for _, arg in table.robot_did("motion")]


# --- pure helpers -------------------------------------------------------------------------------


def test_the_model_answer_is_cleaned_and_clamped() -> None:
    assert parse_vision_guess('{"guess": "Swimming!", "confidence": 0.8}').guess == "swimming"
    parsed = parse_vision_guess('{"guess": "a <b>cat</b> on a mat, really big", "confidence": 7}')
    assert parsed.guess == "a b cat b on" and parsed.confidence == 1.0
    assert parse_vision_guess('{"guess": 3, "confidence": "high"}').confidence == 0.0
    assert parse_vision_guess("{}").guess == ""
    assert clean_guess("playing   the_guitar...") == "playing the guitar"


def test_rejected_guesses_match_with_or_without_article_and_plural() -> None:
    assert guess_key("A Cat") == guess_key("cats") == "cat"
    assert is_rejected("the swimming", ["swimming"])
    assert not is_rejected("boxing", ["swimming", "a cat"])
    assert is_rejected("robot dancing", ["dancing"])  # seen with the real gpt-5-nano
    assert is_rejected("a big cat", ["a cat"])
    assert not is_rejected("catwalk", ["a cat"])


@pytest.mark.parametrize(
    ("heard", "kind"),
    [
        ("yes!", "yes"),
        ("yeah that's it", "yes"),
        ("correct", "yes"),
        ("no", "no"),
        ("nope, keep trying", "no"),
        ("that's not it", "no"),
        ("it isn't", "no"),
        ("hmm, I'm a fish", "unclear"),
        ("", "unclear"),
    ],
)
def test_yes_no_keywords(heard: str, kind: str) -> None:
    assert answer_kind(heard, YES, NO) == kind


def test_the_text_for_the_model_lists_earlier_and_rejected_guesses() -> None:
    text = build_vision_text(4, ["a dog", "swimming"], ["swimming"])
    assert "Snapshot 4" in text
    assert "earlier guesses this round: a dog, swimming" in text
    assert "Rejected guesses (wrong, never repeat them): swimming" in text
    assert "(none)" in build_vision_text(1, [], [])


def test_the_prompt_file_is_read_next_to_games_yaml(tmp_path: Path) -> None:
    prompt = read_prompt(CONFIG_DIR, "prompts/reverse_crocodile.txt")
    assert '"guess"' in prompt and '"confidence"' in prompt and "rejected" in prompt
    with pytest.raises(ConfigError, match="not found"):
        read_prompt(tmp_path, "prompts/missing.txt")
    (tmp_path / "empty.txt").write_text("  \n", encoding="utf-8")
    with pytest.raises(ConfigError, match="empty"):
        read_prompt(tmp_path, "empty.txt")


# --- the guess flow -----------------------------------------------------------------------------


async def test_a_sure_guess_is_said_at_once_and_yes_celebrates(fx: Fixtures) -> None:
    table = await table_for(fx, answers=[seen("swimming", 0.9)], script=["yes!"])

    outcome = await table.play(GAME)

    played = the_round(table)
    assert outcome.result == "completed" and outcome.fallback is None
    assert (played["result"], played["winner"], played["mode"]) == ("guessed", "robot", "vision")
    (guess,) = played["inputs"]["guesses"]
    assert guess == {
        "guess": "swimming",
        "confidence": 0.9,
        "frame": 1,
        "answer": "yes",
        "heard": "yes!",
        "at_ms": 2000,  # first_snapshot_s
    }
    lines = table.s.pipi_lines()
    assert lines[:3] == ["reverse_croc_rules", "reverse_croc_go", "reverse_croc_guess_1"]
    assert "reverse_croc_correct" in lines
    assert "Are you... swimming?" in table.s.pipi_said()
    assert "I got it: swimming!" in table.s.pipi_said()[-1]
    assert "celebrate" in motions(table) and "excited" in motions(table)
    assert camera_of(table).closed >= 1  # the webcam is released after the round
    memory = table.s.ctl.state.memory.game_events
    assert memory[-1].summary == "You acted out swimming and I guessed it!"


async def test_unsure_guesses_wait_for_more_snapshots_then_say_the_best_one(
    fx: Fixtures,
) -> None:
    answers = [seen("a dog", 0.3), seen("a cat", 0.5), seen("a horse", 0.2)]
    table = await table_for(fx, answers=answers, script=["yes"])

    await table.play(GAME)

    played = the_round(table)
    (guess,) = played["inputs"]["guesses"]
    assert (guess["guess"], guess["frame"], guess["at_ms"]) == ("a cat", 2, 8000)
    assert "reverse_croc_guess_unsure" in table.s.pipi_lines()  # not sure: "maybe ...?"
    assert "Hmm... maybe a cat?" in table.s.pipi_said()
    assert len(model_of(table).calls) == 3  # frames_per_guess


async def test_no_keeps_watching_and_a_rejected_guess_is_never_repeated(fx: Fixtures) -> None:
    answers = [
        seen("swimming", 0.9),
        seen("swimming", 0.95),  # the model repeats the rejected guess: ignored
        seen("Swimming", 0.8),
        seen("flying", 0.7),
    ]
    table = await table_for(fx, answers=answers, script=["no", "yes"])

    await table.play(GAME)

    played = the_round(table)
    said = [(g["guess"], g["answer"]) for g in played["inputs"]["guesses"]]
    assert said == [("swimming", "no"), ("flying", "yes")]
    assert played["inputs"]["rejected"] == ["swimming"]
    assert "reverse_croc_wrong" in table.s.pipi_lines()
    looks = table.s.data("vision_guess")
    assert [look["repeat"] for look in looks] == [False, True, True, False]
    # the model is told what was rejected, from the next snapshot on
    texts = [text for _, text, _ in model_of(table).calls]
    assert "never repeat them): (none)" in texts[0]
    assert all("never repeat them): swimming" in text for text in texts[1:])


async def test_after_max_guesses_pipi_gives_up_and_asks_what_it_was(fx: Fixtures) -> None:
    answers = [seen("a dog", 0.9), seen("a cat", 0.9), seen("a fish", 0.9)]
    table = await table_for(fx, answers=answers, script=["no", "nope", "wrong", "a penguin"])

    outcome = await table.play(GAME)

    played = the_round(table)
    assert outcome.result == "completed"
    assert (played["result"], played["winner"]) == ("revealed", "participant")
    assert played["inputs"]["end_reason"] == "max_guesses"
    assert played["inputs"]["answer"] == "a penguin"  # what it was: logged
    assert played["inputs"]["rejected"] == ["a dog", "a cat", "a fish"]
    lines = table.s.pipi_lines()
    assert lines[-2:] == ["reverse_croc_give_up", "reverse_croc_answer_thanks"]
    assert [line for line in lines if line.startswith("reverse_croc_guess_")] == [
        "reverse_croc_guess_1",
        "reverse_croc_guess_2",
        "reverse_croc_guess_3",
    ]
    assert "shrug" in motions(table)


async def test_time_runs_out_when_the_model_sees_nothing(fx: Fixtures) -> None:
    table = await table_for(fx, settings={"max_round_s": 12})  # model default: no guess

    await table.play(GAME)

    played = the_round(table)
    assert played["inputs"]["end_reason"] == "timeout" and played["inputs"]["guesses"] == []
    assert played["inputs"]["frames"] == 4  # at 2, 5, 8, 11 s
    assert played["timings"]["watch_ms"] == 12_000
    assert played["inputs"]["answer"] is None  # silent after "what was it?"
    assert table.s.pipi_lines()[-2:] == ["reverse_croc_give_up", "reverse_croc_no_answer"]


async def test_an_unclear_answer_gets_one_yes_or_no_question(fx: Fixtures) -> None:
    table = await table_for(fx, answers=[seen("dancing", 0.9)], script=["hmm what", "yes"])

    await table.play(GAME)

    (guess,) = the_round(table)["inputs"]["guesses"]
    assert (guess["answer"], guess["heard"]) == ("yes", "yes")
    assert "reverse_croc_yes_or_no" in table.s.pipi_lines()


async def test_silence_twice_counts_as_no(fx: Fixtures) -> None:
    answers = [seen("dancing", 0.9), seen("boxing", 0.9)]
    table = await table_for(fx, answers=answers, script=[None, None, "yes"])

    await table.play(GAME)

    guesses = the_round(table)["inputs"]["guesses"]
    assert [(g["guess"], g["answer"]) for g in guesses] == [
        ("dancing", "unclear"),
        ("boxing", "yes"),
    ]


async def test_two_rounds_use_the_next_round_line(fx: Fixtures) -> None:
    answers = [seen("swimming", 0.9), seen("boxing", 0.9)]
    table = await table_for(fx, answers=answers, script=["yes", "yes"], settings={"rounds": 2})

    outcome = await table.play(GAME)

    assert outcome.rounds == 2
    lines = table.s.pipi_lines()
    assert lines.count("reverse_croc_rules") == 1 and "reverse_croc_next" in lines


# --- failures and fallbacks ---------------------------------------------------------------------


async def test_a_model_timeout_is_logged_and_the_next_snapshot_still_works(
    fx: Fixtures,
) -> None:
    model = FakeVisionModel([FakeVisionModel.HANG, seen("swimming", 0.9)])
    table = await table_for(fx, model=model, script=["yes"], settings={"vision_timeout_s": 0.05})

    await table.play(GAME)

    looks = table.s.data("vision_guess")
    assert (looks[0]["ok"], looks[0]["timed_out"]) == (False, True)
    assert "timeout" in looks[0]["error"]
    assert (looks[1]["ok"], looks[1]["guess"]) == (True, "swimming")
    played = the_round(table)
    assert played["result"] == "guessed" and played["inputs"]["failed_frames"] == 1
    assert table.s.data("game_fallback") == []


async def test_repeated_failures_end_the_game_gracefully_and_it_is_not_offered_again(
    fx: Fixtures,
) -> None:
    model = FakeVisionModel([RuntimeError("network down"), "not json at all"])
    table = await table_for(fx, model=model, script=["a robot"], settings={"rounds": 2})

    outcome = await table.play(GAME)

    assert outcome.result == "aborted" and outcome.fallback == "no_vision"
    played = the_round(table)
    assert (played["result"], played["winner"]) == ("vision_failed", None)
    assert played["inputs"]["answer"] == "a robot"
    (fallback,) = table.s.data("game_fallback")
    assert (fallback["game"], fallback["from"], fallback["to"]) == (GAME, "vision", "none")
    assert "invalid output" in fallback["reason"]
    assert "reverse_croc_vision_failed" in table.s.pipi_lines()
    assert "sad" in motions(table)
    game = table.s.ctl.registry.implementation(GAME)
    assert game is not None and not game.can_play()
    assert game not in table.s.ctl.registry.available(table.ctx.capabilities)


async def test_a_broken_camera_counts_as_a_failure(fx: Fixtures) -> None:
    camera = FakeSnapshotCamera(fail=[SnapshotError("camera: no permission")] * 2)
    table = await table_for(fx, camera=camera)

    outcome = await table.play(GAME)

    assert outcome.result == "aborted"
    looks = table.s.data("vision_guess")
    assert [look["error"] for look in looks] == ["SnapshotError: camera: no permission"] * 2
    assert model_of(table).calls == []  # no image, no model call
    assert camera.closed >= 1


async def test_a_hanging_camera_times_out(fx: Fixtures) -> None:
    camera = FakeSnapshotCamera(hang=True)
    table = await table_for(fx, camera=camera, settings={"vision_timeout_s": 0.05})

    outcome = await table.play(GAME)

    assert outcome.result == "aborted"
    assert all(look["timed_out"] for look in table.s.data("vision_guess"))


async def test_without_camera_or_model_the_game_is_not_offered(fx: Fixtures) -> None:
    table = await table_for(fx, with_vision=False)
    registry = table.s.ctl.registry
    game = registry.implementation(GAME)
    assert game is not None
    caps = capabilities(table.s.ctl.ctx)
    assert {"snapshot_camera", "vision_llm"}.isdisjoint(caps)
    assert not registry.playable(game, caps)

    outcome = await table.play(GAME)  # e.g. started by the WoZ anyway

    assert outcome.result == "unavailable"
    assert table.s.pipi_lines() == ["game_unavailable_now"]
    start = table.s.data("game_start")[0]
    assert start["missing_requirements"] == ["snapshot_camera", "vision_llm"]
    (fallback,) = table.s.data("game_fallback")
    assert fallback["reason"] == "missing: snapshot_camera, vision_llm"


async def test_with_camera_and_model_the_capabilities_allow_the_game(fx: Fixtures) -> None:
    table = await table_for(fx)
    caps = capabilities(table.s.ctl.ctx)
    assert {"snapshot_camera", "vision_llm"} <= caps
    game = table.s.ctl.registry.implementation(GAME)
    assert game is not None and table.s.ctl.registry.playable(game, caps)


# --- privacy ------------------------------------------------------------------------------------


async def test_the_image_never_appears_in_any_log_event(fx: Fixtures) -> None:
    answers = [seen("swimming", 0.9), RuntimeError("boom"), seen("boxing", 0.9)]
    table = await table_for(fx, answers=answers, script=["no", "yes"])

    await table.play(GAME)

    model = model_of(table)
    assert model.calls and all(image == FAKE_JPEG for _, _, image in model.calls)
    log_text = (table.s.logger.folder / "events.jsonl").read_text("utf-8")
    encoded = base64.b64encode(FAKE_JPEG).decode("ascii")
    assert "FAKE-JPEG" not in log_text and encoded not in log_text
    assert "image" not in log_text.casefold() and "data:" not in log_text
    looks = table.s.data("vision_guess")
    assert set(looks[0]) == {
        "game",
        "round",
        "frame",
        "ok",
        "guess",
        "confidence",
        "repeat",
        "latency_ms",
        "timed_out",
        "error",
    }
    assert not list(table.s.logger.folder.rglob("*.jp*g"))  # nothing written to disk
