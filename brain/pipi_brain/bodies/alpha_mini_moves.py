"""``config/alpha_mini.yaml``: the real Alpha Mini's moves, built only from known RidK names.

A move is a list of steps; a step is a built-in behavior (``rom.optional.behavior.play``), a
list of keyframes (``rom.actuator.motor.write``) or ``rest: <ms>``: one keyframe that glides
every joint of the file's ``rest_pose`` (measured on the robot) back to its rest value. A
``rest`` step is turned into that keyframe when the file is loaded. The file has two sets of
moves:

- ``moves``: checked against ``verified`` (joints with a safe range, behaviors) — names taken
  from the course's example scripts and seen working on the robot. The session plays these.
- ``lab_moves``: richer moves checked against ``documented`` — names and ranges from the
  official RidK manual (docs/ridk/, see the file's header for the pages). They are tried in the
  lab with ``robot_check --steps moves`` first; ``use_lab_moves: true`` then makes the session
  play a lab move in place of the move with the same name (and adds the lab-only names).

Every move is checked at startup: an unlisted joint or behavior, or a value outside the range,
is a ConfigError. Lab moves must also end at the rest pose (except the ``held_moves``) and never
hold an elbow straight (``lower.roll`` 0 is its limit: the motors tremble there). RidK names
are never guessed (see the file's header). ``voice`` says how the robot speaks: ``builtin``
(``rie.dialogue.say``) or ``pipi`` (Pipi's own TTS audio; not available on the Alpha Mini:
``rom.actuator.audio.play`` is ``no_such_procedure`` there, lab Nov 27).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from pipi_brain.config import ConfigError, read_yaml

BEHAVIOR_URI = "rom.optional.behavior.play"
MOTOR_URI = "rom.actuator.motor.write"
# A motion call returns when the robot has finished (measured Nov 24), so its timeout must be
# longer than the move itself: at least the step's own length plus this margin.
MOTION_MARGIN_S = 10.0
# lower.roll at or above this is a straight elbow = the joint's limit (0.0). Holding it there
# made the robot tremble (lab, Nov 27): allowed for one keyframe hop, never held or ended on.
STRAIGHT_ELBOW_RAD = -0.05
ELBOW_SUFFIX = ".lower.roll"
REST_TOLERANCE_RAD = 1e-6

Voice = Literal["builtin", "pipi"]
MoveSet = Literal["verified", "lab"]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Keyframe(_Model):
    time: int = Field(gt=0)  # ms from the start of the step
    data: dict[str, float] = Field(min_length=1)  # joint -> radians


class MoveStep(_Model):
    behavior: str | None = Field(default=None, min_length=1)
    frames: tuple[Keyframe, ...] | None = Field(default=None, min_length=1)
    rest: int | None = Field(default=None, gt=0)  # glide to rest_pose in this many ms
    min_ms: int = Field(default=0, ge=0)  # wait at least this long before the next step

    @model_validator(mode="after")
    def _one_kind(self) -> MoveStep:
        kinds = [self.behavior, self.frames, self.rest]
        if sum(kind is not None for kind in kinds) != 1:
            raise ValueError("a step needs exactly one of 'behavior', 'frames' or 'rest'")
        if self.frames is not None:
            times = [frame.time for frame in self.frames]
            if times != sorted(set(times)):
                raise ValueError(f"keyframe times must increase: {times}")
        return self

    @property
    def duration_s(self) -> float:
        """The least time this step takes (frames: the last keyframe; rest: its ms; behavior:
        ``min_ms``)."""
        last_ms = self.frames[-1].time if self.frames else (self.rest or 0)
        return max(last_ms, self.min_ms) / 1000

    def timeout_s(self, call_timeout_s: float) -> float:
        """How long to wait for this step's call: never shorter than the step itself + margin."""
        return max(call_timeout_s, self.duration_s + MOTION_MARGIN_S)

    def call(self) -> tuple[str, dict[str, Any]]:
        """The RidK call for this step, exactly in the course examples' form."""
        if self.rest is not None:
            raise ValueError("a 'rest' step is played only after resolve_rest (load_robot_file)")
        if self.behavior is not None:
            return BEHAVIOR_URI, {"name": self.behavior}
        frames = [{"time": f.time, "data": dict(f.data)} for f in self.frames or ()]
        return MOTOR_URI, {"frames": frames, "force": True}


Steps = tuple[MoveStep, ...]


def resolve_rest(steps: Steps, rest_pose: Mapping[str, float]) -> Steps:
    """``rest: <ms>`` steps -> one keyframe at <ms> with every rest_pose joint (new steps)."""
    return tuple(
        MoveStep(
            frames=(Keyframe(time=step.rest, data=dict(rest_pose)),),
            min_ms=step.min_ms,
        )
        if step.rest is not None
        else step
        for step in steps
    )


class Allowed(_Model):
    """The joints (with a ``[min, max]`` range in radians) and behaviors a set of moves may use."""

    joints: dict[str, tuple[float, float]] = Field(min_length=1)
    behaviors: tuple[str, ...] = ()


class MovesFile(_Model):
    use_lab_moves: bool = False  # true = play lab_moves in place of moves (after the lab test)
    voice: Voice = "builtin"
    verified: Allowed
    moves: dict[str, Steps] = Field(min_length=1)
    documented: Allowed | None = None
    rest_pose: dict[str, float] | None = None  # joint -> rad, measured standing (lab Nov 27)
    held_moves: tuple[str, ...] = ()  # lab moves a game holds: they need not end at rest
    lab_moves: dict[str, Steps] = Field(default_factory=dict)


class MoveLibrary:
    def __init__(self, moves: Mapping[str, Steps]) -> None:
        self._moves = MappingProxyType(dict(moves))

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(self._moves)

    def get(self, name: str) -> Steps | None:
        return self._moves.get(name)

    def missing(self, names: Iterable[str]) -> list[str]:
        return sorted({name for name in names if name not in self._moves})


@dataclass(frozen=True)
class RobotFile:
    """Everything alpha_mini.yaml says, checked."""

    moves: MoveLibrary  # what the body plays: `moves`, overridden by `lab_moves` when switched on
    lab_moves: MoveLibrary  # only the lab moves (robot_check's `moves` step tries these)
    verified_moves: MoveLibrary  # only `moves` (course-example calls): the safe fallback set
    move_set: MoveSet  # "lab" when use_lab_moves is true
    voice: Voice


def check_moves(moves: Mapping[str, Steps], allowed: Allowed, kind: str) -> list[str]:
    """Every use of a joint or behavior that ``allowed`` does not list, or a value outside its
    range. ``kind`` names the list in the message ("verified" / "documented")."""
    problems: list[str] = []
    for joint, (low, high) in allowed.joints.items():
        if low > high:
            problems.append(f"{kind} range for {joint} is empty: [{low}, {high}]")
    for name, steps in moves.items():
        for index, step in enumerate(steps, start=1):
            where = f"move {name!r} step {index}"
            if step.behavior is not None and step.behavior not in allowed.behaviors:
                problems.append(f"{where}: behavior {step.behavior!r} is not {kind}")
            for frame in step.frames or ():
                for joint, value in frame.data.items():
                    limits = allowed.joints.get(joint)
                    if limits is None:
                        problems.append(f"{where}: joint {joint!r} is not {kind}")
                    elif not limits[0] <= value <= limits[1]:
                        problems.append(
                            f"{where}: {joint}={value} is outside the {kind} range "
                            f"[{limits[0]}, {limits[1]}]"
                        )
    return problems


def check_verified_is_documented(verified: Allowed, documented: Allowed) -> list[str]:
    """What we saw working must also be in the manual (a typo in one list shows up here)."""
    problems = [
        f"verified behavior {name!r} is not documented"
        for name in verified.behaviors
        if name not in documented.behaviors
    ]
    for joint, (low, high) in verified.joints.items():
        limits = documented.joints.get(joint)
        if limits is None:
            problems.append(f"verified joint {joint!r} is not documented")
        elif not limits[0] <= low <= high <= limits[1]:
            problems.append(f"verified range of {joint} is wider than the documented one")
    return problems


def check_rest_pose(rest_pose: Mapping[str, float], documented: Allowed) -> list[str]:
    """The rest pose uses only documented joints, inside their ranges."""
    if not rest_pose:
        return ["rest_pose is empty"]
    return check_moves(
        {"rest_pose": (MoveStep(frames=(Keyframe(time=1, data=dict(rest_pose)),)),)},
        documented,
        "documented",
    )


def check_ends_at_rest(
    moves: Mapping[str, Steps], rest_pose: Mapping[str, float], held: Iterable[str]
) -> list[str]:
    """Every lab move outside ``held`` leaves each joint it moved at its rest value (a behavior
    may move anything: after one, the move must end with a full ``rest``). Resolved steps."""
    problems: list[str] = []
    held_names = set(held)
    for name, steps in moves.items():
        if name in held_names:
            continue
        last_behavior = max((i for i, s in enumerate(steps) if s.behavior), default=-1)
        moved = set(rest_pose) if last_behavior >= 0 else _joints(steps)
        final: dict[str, float] = {}
        for step in steps[last_behavior + 1 :]:
            for frame in step.frames or ():
                final.update(frame.data)
        off = sorted(
            joint
            for joint in moved & set(rest_pose)
            if abs(final.get(joint, float("inf")) - rest_pose[joint]) > REST_TOLERANCE_RAD
        )
        if off:
            problems.append(
                f"move {name!r} does not end at rest_pose ({', '.join(off)}): end it with "
                "'- rest: 800' or list it in held_moves"
            )
    return problems


def check_elbows(moves: Mapping[str, Steps]) -> list[str]:
    """A straight elbow (lower.roll ~0 = its limit) only as one keyframe hop: never in two
    keyframes in a row, never in a step's last keyframe (held there, the robot trembles)."""
    problems: list[str] = []
    for name, steps in moves.items():
        for index, step in enumerate(steps, start=1):
            frames = step.frames or ()
            for position, frame in enumerate(frames):
                for joint in _straight_elbows(frame):
                    nxt = frames[position + 1] if position + 1 < len(frames) else None
                    if nxt is None or joint in _straight_elbows(nxt):
                        problems.append(
                            f"move {name!r} step {index}: {joint} is held straight at "
                            f"{frame.time} ms (use about -0.15, or -0.873 = rest)"
                        )
    return problems


def _straight_elbows(frame: Keyframe) -> set[str]:
    return {
        joint
        for joint, value in frame.data.items()
        if joint.endswith(ELBOW_SUFFIX) and value >= STRAIGHT_ELBOW_RAD
    }


def _joints(steps: Steps) -> set[str]:
    return {joint for step in steps for frame in step.frames or () for joint in frame.data}


def _uses_rest(moves: Mapping[str, Steps]) -> list[str]:
    return sorted(name for name, steps in moves.items() if any(s.rest for s in steps))


def check_file(parsed: MovesFile) -> list[str]:
    """Every problem in the file (empty = ok). Rest steps are checked resolved."""
    moves, lab_moves, problems = resolved_moves(parsed)
    problems += check_moves(moves, parsed.verified, "verified")
    if parsed.documented is None:
        if parsed.lab_moves:
            problems.append("lab_moves need a 'documented:' section to be checked against")
        return problems
    problems += check_verified_is_documented(parsed.verified, parsed.documented)
    problems += check_moves(lab_moves, parsed.documented, "documented")
    if parsed.rest_pose is not None:
        problems += check_rest_pose(parsed.rest_pose, parsed.documented)
        problems += check_ends_at_rest(lab_moves, parsed.rest_pose, parsed.held_moves)
    problems += [
        f"held_moves: {name!r} is not a lab move"
        for name in parsed.held_moves
        if name not in parsed.lab_moves
    ]
    problems += check_elbows(lab_moves)
    return problems


def resolved_moves(parsed: MovesFile) -> tuple[dict[str, Steps], dict[str, Steps], list[str]]:
    """``moves`` and ``lab_moves`` with their rest steps turned into keyframes, and the
    problems (a rest step without a rest_pose)."""
    rest_pose = parsed.rest_pose
    if rest_pose is None:
        users = _uses_rest(parsed.moves) + _uses_rest(parsed.lab_moves)
        problems = [f"move {name!r} uses 'rest' but the file has no rest_pose" for name in users]
        return dict(parsed.moves), dict(parsed.lab_moves), problems
    moves = {name: resolve_rest(steps, rest_pose) for name, steps in parsed.moves.items()}
    lab = {name: resolve_rest(steps, rest_pose) for name, steps in parsed.lab_moves.items()}
    return moves, lab, []


def load_robot_file(path: Path) -> RobotFile:
    """Read and validate alpha_mini.yaml. Raises ConfigError with a readable message."""
    raw = read_yaml(path)
    try:
        parsed = MovesFile.model_validate(raw)
    except ValidationError as exc:
        raise ConfigError(f"Invalid Alpha Mini moves in {path}:\n{exc}") from exc
    problems = check_file(parsed)
    if problems:
        raise ConfigError(
            f"Alpha Mini moves in {path} use RidK names or values that are not allowed "
            "(verified: test them in the lab first; documented: only names from the manual):"
            "\n  - " + "\n  - ".join(problems)
        )
    moves, lab_moves, _ = resolved_moves(parsed)
    played = {**moves, **lab_moves} if parsed.use_lab_moves else moves
    return RobotFile(
        moves=MoveLibrary(played),
        lab_moves=MoveLibrary(lab_moves),
        verified_moves=MoveLibrary(moves),
        move_set="lab" if parsed.use_lab_moves else "verified",
        voice=parsed.voice,
    )


REST_MS = 800


def rest_step(path: Path, ms: int = REST_MS) -> MoveStep | None:
    """One keyframe back to the file's ``rest_pose`` (None: the file has none). ConfigError."""
    load_robot_file(path)  # the whole file must be valid
    rest_pose = MovesFile.model_validate(read_yaml(path)).rest_pose
    if rest_pose is None:
        return None
    return MoveStep(frames=(Keyframe(time=ms, data=dict(rest_pose)),))


def load_moves(path: Path) -> MoveLibrary:
    """The moves the body plays (see ``load_robot_file``). Raises ConfigError."""
    return load_robot_file(path).moves
