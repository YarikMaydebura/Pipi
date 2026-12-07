"""alpha_mini.yaml's manual-based part: `documented`, `lab_moves`, `use_lab_moves`, `voice`.

These tests hold the lab moves to our own safety rules (the file's header): only names and
ranges from the manual or measured on the robot (Nov 27), back to the measured rest pose at the
end, no elbow held straight, short, not too fast, the hands never pressed together. No test
reaches the robot.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from pipi_brain.bodies.alpha_mini_moves import MOTION_MARGIN_S, MoveStep, load_robot_file
from pipi_brain.config import ConfigError
from pipi_brain.games.config import load_games_config
from pipi_brain.games.motions import load_motions
from pipi_brain.tools.robot_check import COURSE_EXAMPLE_URIS, DOCUMENTED_URIS

from .conftest import CONFIG_DIR

# The manual's ranges ([UBI] p.2, [AM] p.34-35); lower.roll limited to -1.2 (collides at min).
MANUAL_RANGES = {
    "body.head.yaw": (-0.8727, 0.8727),
    "body.head.roll": (-0.1746, 0.1746),
    "body.head.pitch": (-0.1746, 0.1746),
    "body.arms.right.upper.pitch": (-2.5944, 1.5944),
    "body.arms.left.upper.pitch": (-2.5944, 1.5944),
    "body.arms.right.lower.roll": (-1.2, 0.0),
    "body.arms.left.lower.roll": (-1.2, 0.0),
    "body.torso.yaw": (-0.8727, 0.8727),
}
# [AM] p.33, "Standard behaviors": the names our documented list may use.
MANUAL_BEHAVIORS = {
    "BlocklyStand",
    "BlocklyMoveForward",
    "BlocklyTurnLeft",
    "BlocklyTurnRight",
    "BlocklyTurnAround",
    "BlocklyTouchHead",
    "BlocklyWaveRightArm",
    "BlocklyTouchKnees",
    "BlocklyTouchToes",
    "BlocklyDuck",
    "BlocklyArmsForward",
    "BlocklyLeftArmForward",
    "BlocklyRightArmForward",
    "BlocklyArmsBackward",
    "BlocklyLeftArmUp",
    "BlocklyRightArmUp",
    "BlocklyLeftArmSide",
    "BlocklyTouchShoulders",
    "BlocklyRightArmSide",
    "BlocklySitDown",
    "BlocklyDab",
    "BlocklyBow",
    "BlocklyFreeWalk",
    "BlocklyRobotDance",
    "BlocklyDabLong",
    "BlocklySneeze",
    "BlocklyHappyBirthday",
    "BlocklyGangnamStyle",
    "BlocklyMacarena",
    "BlocklyThriller",
    "BlocklyFlamenco",
    "BlocklySafeStand",
    "BlocklySaxophone",
    "BlocklyCrouch",
    "BlocklyShrug",
    "BlocklyYouAndMe",
    "BlocklyInviteRight",
    "BlocklyLookAtChild",
    "BlocklyLookingUp",
    "BlocklyFearUp",
    "BlocklyApplause",
    "BlocklyDiscoDance",
    "BlocklyVacuum",
    "BlocklyStarWarsStory",
    "BlocklyJingleBells",
    "BlocklyEvolutionOfDance",
    "BlocklyHaka",
    "BlocklyLullaby",
    "BlocklyCaravanPalace",
    "BlocklyAlorsOnDanse",
    "BlocklyCircleOfLife",
    "BlocklyIfYourHappy",
    "BlocklyChickenDance",
}
# Names from rom.optional.behavior.info on Leiden Alpha-2, 2026-11-27 (LAB_20261127-135249.json)
# that the documented list may use, with the measured length (s) where it was watched.
MEASURED_S = {
    "act_cute_avatar": 5.2,
    "BlocklyDab": 5.0,
    "air_kiss_avatar": 4.8,
    "015": 3.8,
    "017": 3.8,
    "021": 3.7,
    "024": 8.6,
    "024_1": 5.7,
    "024_2": 3.2,
    "012_1": 16.5,
    "014": 58.6,
    "002": 15.0,
    # watched in the browse (logs/LAB_20261127-142830.json)
    "Stand/Emotions/Negative/Sad_1": 6.3,
    "Stand/Emotions/Negative/Fearful_1": 3.7,
    "Stand/Gestures/Thinking_2": 4.0,
    "Stand/Gestures/Confused_1": 3.4,
    "Stand/Gestures/Yes_3": 2.0,
    "Stand/Gestures/No_9": 2.5,
    "Stand/Waiting/ShowMuscles_3": 5.0,
    "Stand/Waiting/ScratchHead_1": 5.8,
    "action_003": 4.3,
    "action_007": 6.0,
    "action_011": 5.2,
    "action_014": 4.6,
    "action_017": 5.4,
    "039": 3.0,
    "random_short2": 3.5,
    "boc_goodbye": 4.6,
}
MEASURED_NOT_WATCHED: set[str] = set()
UNWATCHED_GUESS_S = 4.0  # a candidate's length is unknown until the lab re-test
# Sitting (the robot got stuck after 027) and walking (on a table) are never documented.
NEVER = {"027", "027_1", "028", "022", "023", "025", "026", "029", "030", "005", "031"}
REST = {
    "body.head.yaw": 0.0,
    "body.head.roll": 0.0,
    "body.head.pitch": 0.0,
    "body.torso.yaw": 0.0,
    "body.arms.right.upper.pitch": 0.0,
    "body.arms.left.upper.pitch": 0.0,
    "body.arms.right.lower.roll": -0.873,
    "body.arms.left.lower.roll": -0.873,
}
# Longer than the 6 s Crocodile repeat: the bird pose on one leg + back (the body lets a
# running move finish instead of restarting it).
# The words the real robot acts: the team's list (Dec 2), all watched in the Nov 27 lab,
# minus flamingo (Dec 7: the robot fell during a pilot session; the one-leg hold is the likely
# cause, so it is off until a supervised re-test).
WATCHED_WORDS = {
    "act_kungfu",
    "act_dancer",
    "act_kiss",
    "act_drinking",
    "act_angry",
    "act_runner",
    "act_bird",
    "act_laughing",
}
# Watched and fine, but not on the team's list (Dec 2): never picked on the real robot.
DROPPED_WORDS = {"act_boxer", "act_robot", "act_dab"}
# Turned off for safety: the robot fell (Dec 7). Its lab move stays for a supervised re-test.
UNSAFE_WORDS = {"act_flamingo"}
KUNGFU_MAX_S = 3.8  # shortened Dec 2 (was 4.9 s with the rest glide)
RPS = ("shake", "rock", "paper", "scissors")
# a bit over 6 s: the body lets a running move finish instead of restarting it
LONG_MOVES = {"act_flamingo", "act_angry", "act_drinking", "think"}
MAX_LONG_MOVE_S = 11.0
WALKING = {"BlocklyMoveForward", "BlocklyTurnLeft", "BlocklyTurnRight", "BlocklyTurnAround"}
ARMS = ("body.arms.right.upper.pitch", "body.arms.left.upper.pitch")
ARMS_IN_FRONT = -0.5  # both upper.pitch at or below this: the forearms point at each other
ELBOWS = ("body.arms.right.lower.roll", "body.arms.left.lower.roll")
# Poses a game holds until its `rest` (= idle) brings the robot back to neutral.
HELD = {"sleep", "stare_ready", "rps_shake", "rps_rock", "rps_paper", "rps_scissors", "duel_ready"}
STAND_S = 1.0  # BlocklyStand when already standing: 0.9 s (measured Nov 24)
MAX_MOVE_S = 6.0  # Crocodile shows the motion again every 6 s
MAX_RAD_PER_S = 4.0
BOTH_ELBOWS_MIN = -0.8  # both forearms bent in at once: the hands must not meet


def lab() -> dict[str, tuple[MoveStep, ...]]:
    library = load_robot_file(CONFIG_DIR / "alpha_mini.yaml").lab_moves
    return {name: library.get(name) or () for name in library.names}


def final_values(steps: tuple[MoveStep, ...]) -> dict[str, float]:
    values: dict[str, float] = {}
    for step in steps:
        for frame in step.frames or ():
            values.update(frame.data)
    return values


# --- the real file --------------------------------------------------------------------------------


def test_documented_names_and_ranges_come_from_the_manual() -> None:
    raw = yaml.safe_load((CONFIG_DIR / "alpha_mini.yaml").read_text("utf-8"))
    documented = raw["documented"]
    for joint, (low, high) in documented["joints"].items():
        manual_low, manual_high = MANUAL_RANGES[joint]  # no legs, no unknown joint
        assert manual_low <= low <= high <= manual_high, joint
    assert documented["joints"]["body.arms.right.lower.roll"][0] >= -1.2  # safety margin
    allowed = MANUAL_BEHAVIORS | set(MEASURED_S) | MEASURED_NOT_WATCHED
    assert set(documented["behaviors"]) <= allowed
    assert not set(documented["behaviors"]) & (WALKING | {"BlocklyFreeWalk"} | NEVER)
    assert all(isinstance(name, str) for name in documented["behaviors"])  # "015", not 15


def test_the_rest_pose_is_the_measured_one_and_lab_moves_end_there() -> None:
    raw = yaml.safe_load((CONFIG_DIR / "alpha_mini.yaml").read_text("utf-8"))
    assert raw["rest_pose"] == REST
    assert set(raw["held_moves"]) == HELD
    assert lab()["idle"] == (MoveStep.model_validate({"frames": [{"time": 800, "data": REST}]}),)
    for name, steps in lab().items():
        if name not in HELD and any(step.behavior for step in steps):  # may move anything
            assert steps[-1].frames is not None and steps[-1].frames[-1].data == REST, name


def test_the_new_crocodile_moves_use_the_measured_built_ins() -> None:
    moves = lab()
    behaviors = {name: [s.behavior for s in moves[name] if s.behavior] for name in moves}
    assert behaviors["act_flamingo"] == ["024_1", "024_2"]
    assert behaviors["act_bird"] == ["action_011"]  # both feet stay on the ground
    assert behaviors["act_kiss"] == ["air_kiss_avatar"]
    assert behaviors["act_dab"] == ["BlocklyDab"]
    assert behaviors["act_dancer"] == ["action_003"]
    assert behaviors["act_bodybuilder"] == ["Stand/Waiting/ShowMuscles_3"]
    assert behaviors["duel_win"] == ["random_short2"]
    assert behaviors["act_drinking"] == ["action_017"]
    assert behaviors["act_laughing"] == ["039"]
    assert behaviors["act_angry"] == ["action_007"]
    assert behaviors["act_runner"] == ["action_014"]
    assert not {"012_1", "014"} & {b for names in behaviors.values() for b in names}


def test_the_session_plays_the_moves_watched_in_the_nov_27_lab() -> None:
    robot = load_robot_file(CONFIG_DIR / "alpha_mini.yaml")
    assert robot.move_set == "lab" and robot.voice == "builtin"  # audio.play: no_such_procedure
    assert robot.moves.get("act_bird") == robot.lab_moves.get("act_bird")
    motions = load_motions(CONFIG_DIR / "motions.yaml")
    words = load_games_config(CONFIG_DIR / "games.yaml").crocodile.words
    on = {w.motion for w in words if motions.resolve(w.motion, "alpha_mini") is not None}
    assert on == WATCHED_WORDS
    # rejected or never watched: never picked on the real robot
    off = {"act_swimmer", "act_drummer", "act_sleeping", "act_superhero", "act_bodybuilder"}
    off |= DROPPED_WORDS | UNSAFE_WORDS
    assert all(motions.resolve(name, "alpha_mini") is None for name in off)
    assert all(motions.resolve(f"rps_{n}", "alpha_mini") is None for n in RPS)


def test_lab_moves_use_only_documented_calls() -> None:
    for name, steps in lab().items():
        for step in steps:
            uri, _ = step.call()
            assert uri in COURSE_EXAMPLE_URIS | DOCUMENTED_URIS, name


@pytest.mark.parametrize("name", sorted(lab()))
def test_every_lab_move_ends_neutral_short_and_safe(name: str) -> None:
    steps = lab()[name]
    final = final_values(steps)
    if name not in HELD:
        # every joint it moved is back at the measured rest pose
        assert final == {joint: REST[joint] for joint in final}, final
    assert all(s.behavior != "BlocklyStand" for s in steps[1:])  # does not reset the arms
    length_s = sum(behavior_s(s) for s in steps)
    assert length_s <= (MAX_LONG_MOVE_S if name in LONG_MOVES else MAX_MOVE_S), length_s
    for step in steps:
        frames = step.frames or ()
        for before, after in zip(frames, frames[1:], strict=False):
            dt_s = (after.time - before.time) / 1000
            for joint, value in after.data.items():
                if joint in before.data:
                    assert abs(value - before.data[joint]) / dt_s <= MAX_RAD_PER_S, (joint, after)
        for frame in frames:
            in_front = all(frame.data.get(a, 0.0) <= ARMS_IN_FRONT for a in ARMS)
            if in_front and all(e in frame.data for e in ELBOWS):
                assert min(frame.data[e] for e in ELBOWS) >= BOTH_ELBOWS_MIN, frame
        if frames:  # never ends a step with a straight elbow (the joint's limit)
            assert all(frames[-1].data.get(e, -1.0) <= -0.1 for e in ELBOWS), frames[-1]


def behavior_s(step: MoveStep) -> float:
    if step.behavior is None:
        return step.duration_s
    if step.behavior == "BlocklyStand":
        return STAND_S
    measured = MEASURED_S.get(step.behavior)
    if measured is None and step.behavior in MEASURED_NOT_WATCHED:
        measured = UNWATCHED_GUESS_S
    return max(measured or 0.0, step.duration_s)


def test_there_is_a_lab_move_for_every_robot_motion_and_word() -> None:
    motions = load_motions(CONFIG_DIR / "motions.yaml")
    words = load_games_config(CONFIG_DIR / "games.yaml").crocodile.words
    names = set(lab())
    mapped = {motions.resolve(n, "alpha_mini") for n in motions.names} - {None}
    assert mapped <= names
    acted = {w.motion for w in words if motions.resolve(w.motion, "alpha_mini") is not None}
    assert acted <= names and "act_kungfu" in acted
    game_poses = {"stare_ready", "stare_lose", "rps_shake", "rps_rock", "rps_paper"}  # lab only
    assert game_poses | {"rps_scissors", "duel_ready", "duel_draw", "duel_hit", "duel_win"} <= names
    assert {"act_kiss", "act_laughing"} <= acted
    assert "act_flamingo" not in acted  # off since the fall (Dec 7); the lab move is kept
    assert "act_flamingo" in names
    # push-ups (16.5 s) and the moonwalk (walking) have no move: the word stays off
    assert {"act_pushups", "act_moonwalk"}.isdisjoint(names)


# --- loading rules (small files) -----------------------------------------------------------------


def write(tmp_path: Path, **extra: Any) -> Path:
    data = {
        "verified": {"joints": {"body.head.pitch": [-0.1, 0.1]}, "behaviors": ["BlocklyStand"]},
        "moves": {"nod": [{"frames": [{"time": 300, "data": {"body.head.pitch": 0.1}}]}]},
        "documented": {
            "joints": {"body.head.pitch": [-0.17, 0.17], "body.head.yaw": [-0.8, 0.8]},
            "behaviors": ["BlocklyStand", "BlocklyBow"],
        },
        **extra,
    }
    path = tmp_path / "alpha_mini.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return path


def frames(**joints: float) -> list[dict[str, Any]]:
    return [{"frames": [{"time": 300, "data": dict(joints)}]}]


@pytest.mark.parametrize(
    ("extra", "problem"),
    [
        ({"lab_moves": {"x": frames(**{"body.torso.yaw": 0.1})}}, "is not documented"),
        ({"lab_moves": {"x": frames(**{"body.head.yaw": 1.2})}}, "outside the documented range"),
        ({"lab_moves": {"x": [{"behavior": "BlocklyMoonwalk"}]}}, "is not documented"),
        (
            {"documented": None, "lab_moves": {"x": frames(**{"body.head.pitch": 0.1})}},
            "documented:",
        ),
        (
            {"verified": {"joints": {"body.head.roll": [-0.1, 0.1]}}},
            "verified joint 'body.head.roll' is not documented",
        ),
        ({"voice": "robotic"}, "voice"),
    ],
)
def test_lab_moves_outside_the_manual_stop_the_brain(
    tmp_path: Path, extra: dict[str, Any], problem: str
) -> None:
    with pytest.raises(ConfigError, match=problem):
        load_robot_file(write(tmp_path, **extra))


def test_use_lab_moves_replaces_and_adds_moves(tmp_path: Path) -> None:
    lab_moves = {
        "nod": frames(**{"body.head.pitch": 0.17}),
        "bow": [{"behavior": "BlocklyBow", "min_ms": 2000}],
    }
    off = load_robot_file(write(tmp_path, lab_moves=lab_moves))
    assert off.move_set == "verified" and off.moves.names == ("nod",)
    assert set(off.lab_moves.names) == {"nod", "bow"}
    on = load_robot_file(write(tmp_path, lab_moves=lab_moves, use_lab_moves=True, voice="pipi"))
    assert on.move_set == "lab" and on.voice == "pipi"
    assert set(on.moves.names) == {"nod", "bow"}
    (nod,) = on.moves.get("nod") or ()
    assert nod.frames is not None and nod.frames[0].data["body.head.pitch"] == 0.17


def test_a_motion_call_waits_longer_than_the_move_itself() -> None:
    step = MoveStep.model_validate({"frames": [{"time": 25_000, "data": {"body.head.yaw": 0}}]})
    assert step.timeout_s(20) == 25 + 10 and MOTION_MARGIN_S == 10
    short = MoveStep.model_validate({"behavior": "BlocklyStand"})
    assert short.timeout_s(20) == 20


# --- the rest pose and the elbow rule (small files) ----------------------------------------------

ARM_DOC = {
    "body.head.pitch": [-0.17, 0.17],
    "body.arms.right.upper.pitch": [-2.5, 1.5],
    "body.arms.right.lower.roll": [-1.2, 0.0],
}
SMALL_REST = {
    "body.head.pitch": 0.0,
    "body.arms.right.upper.pitch": 0.0,
    "body.arms.right.lower.roll": -0.873,
}


def with_rest(tmp_path: Path, lab_moves: dict[str, Any], **extra: Any) -> Path:
    documented = {"joints": ARM_DOC, "behaviors": ["BlocklyStand", "BlocklyBow"]}
    settings = {"documented": documented, "rest_pose": SMALL_REST, "lab_moves": lab_moves}
    return write(tmp_path, **{**settings, **extra})


def arm(*values: tuple[int, float, float]) -> dict[str, Any]:
    keyframes = [
        {"time": t, "data": {"body.arms.right.upper.pitch": up, "body.arms.right.lower.roll": el}}
        for t, up, el in values
    ]
    return {"frames": keyframes}


def test_a_rest_step_glides_every_rest_pose_joint_back(tmp_path: Path) -> None:
    lab_moves = {"raise": [arm((400, -1.5, -0.5)), {"rest": 800}], "idle": [{"rest": 600}]}
    robot = load_robot_file(with_rest(tmp_path, lab_moves))
    *_, rest = robot.lab_moves.get("raise") or ()
    assert rest.frames is not None and rest.frames[0].time == 800
    assert rest.frames[0].data == SMALL_REST and rest.duration_s == 0.8
    (idle,) = robot.lab_moves.get("idle") or ()
    uri, kwargs = idle.call()
    assert uri == "rom.actuator.motor.write" and kwargs["frames"][0]["time"] == 600


def test_an_unresolved_rest_step_is_never_sent() -> None:
    with pytest.raises(ValueError, match="resolve_rest"):
        MoveStep.model_validate({"rest": 800}).call()
    with pytest.raises(ValueError, match="exactly one"):
        MoveStep.model_validate({"rest": 800, "behavior": "BlocklyStand"})


@pytest.mark.parametrize(
    ("lab_moves", "extra", "problem"),
    [
        # ends with the arm up (and with BlocklyStand: it does not reset the arms)
        ({"x": [arm((400, -1.5, -0.5))]}, {}, "does not end at rest_pose"),
        ({"x": [arm((400, -1.5, -0.5)), {"behavior": "BlocklyStand"}]}, {}, "does not end"),
        ({"x": [{"behavior": "BlocklyBow"}]}, {}, "does not end at rest_pose"),
        # a straight elbow (its limit) held for two keyframes, or at the end of a step
        ({"x": [arm((300, -1.5, 0.0), (600, -1.2, 0.0)), {"rest": 800}]}, {}, "held straight"),
        ({"x": [arm((300, -1.5, -0.02))]}, {"held_moves": ["x"]}, "held straight"),
        ({"x": [{"rest": 800}]}, {"held_moves": ["nope"]}, "'nope' is not a lab move"),
        ({"x": [{"rest": 800}]}, {"rest_pose": {"body.torso.yaw": 0.0}}, "not documented"),
        ({"x": [{"rest": 800}]}, {"rest_pose": {"body.head.pitch": 0.5}}, "outside"),
        ({"x": [{"rest": 800}]}, {"rest_pose": None}, "uses 'rest' but the file has no"),
    ],
)
def test_lab_moves_must_end_at_rest_and_never_hold_a_straight_elbow(
    tmp_path: Path, lab_moves: dict[str, Any], extra: dict[str, Any], problem: str
) -> None:
    with pytest.raises(ConfigError, match=problem):
        load_robot_file(with_rest(tmp_path, lab_moves, **extra))


def test_held_moves_may_stay_and_one_straight_hop_is_fine(tmp_path: Path) -> None:
    lab_moves = {
        "pose": [arm((400, -1.5, -0.8))],  # held: stays up
        "jab": [arm((300, -1.6, 0.0), (600, -1.3, -0.8)), {"rest": 800}],  # one straight hop
    }
    robot = load_robot_file(with_rest(tmp_path, lab_moves, held_moves=["pose"]))
    assert set(robot.lab_moves.names) == {"pose", "jab"}


def test_kung_fu_is_short() -> None:
    """Stance, a punch each side, a bow: no high block, no hold (Dec 2)."""
    assert sum(behavior_s(step) for step in lab()["act_kungfu"]) <= KUNGFU_MAX_S
