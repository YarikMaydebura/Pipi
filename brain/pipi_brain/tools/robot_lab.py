"""The lab steps of ``robot_check`` that need a person watching the robot.

- ``info``: asks the robot for its own lists (behaviors, motors, everything; [AM] p.19-20) and
  its joint angles right now ([AM] p.13-15), saves them raw in the report and prints the
  behavior names that look like moves we want (kung fu, push-ups, moonwalk, ...).
- ``pitch``: head pitch +0.17, then -0.17 rad, and asks which one looked DOWN.
- ``moves``: plays each lab move of ``config/alpha_mini.yaml`` and asks "OK on the robot?".
  A behavior that returns in under 0.5 s gets a warning: an unknown name returns OK at once
  and does nothing (lab Nov 27), and so does every behavior once the robot is stuck.
  Ctrl+C or ``q`` ends it safely: motors and behavior are stopped, the robot stands, then the
  arms glide to the measured rest pose (BlocklyStand does not reset them).
- ``audioplay``: a 1.5 s test sound sent INSIDE the WAMP message (``rom.actuator.audio.play``,
  [AM] p.18), so the robot needs no URL from the laptop; asks "did you hear it?".

Every call has a timeout; every answer is recorded in the ``ROBOTCHECK_*.json`` report.
Page numbers are the printed pages of docs/ridk/Manual Advanced Programming.pdf ([AM]).
"""

from __future__ import annotations

import asyncio
import contextlib
import signal
import threading
import time
from collections.abc import Awaitable, Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Protocol

from pipi_brain.bodies.alpha_mini_moves import MoveStep
from pipi_brain.bodies.robot_audio import ROBOT_AUDIO_RATE, robot_pcm, robot_wav
from pipi_brain.resilience import elapsed_ms_since, timed_call
from pipi_brain.speech.base import SpeechAudio
from pipi_brain.tools.babble import CHARS_PER_S, babble

INFO_URIS = (
    "rom.optional.behavior.info",  # [AM] p.19: the behaviors this robot can play
    "rom.actuator.motor.info",  # [AM] p.17: the motor modality
    "rom.data.info",  # [AM] p.20: all modalities in one answer
    "rom.sensor.proprio.read",  # [AM] p.13-15: the joint angles right now (one frame)
)
BEHAVIOR_INFO_URI = INFO_URIS[0]
# Behavior names to point out in the `info` step: the built-in moves we would like as
# Crocodile words. Their exact names are not in the manual, so the robot's own list decides.
BEHAVIOR_KEYWORDS = (
    "kung", "fu", "tai", "chi", "push", "up", "moon", "walk",
    "dance", "sport", "exercise", "karate", "fight",
)  # fmt: skip
MOTOR_URI = "rom.actuator.motor.write"
BEHAVIOR_URI = "rom.optional.behavior.play"
MOTOR_STOP_URI = "rom.actuator.motor.stop"  # [AM] p.17
BEHAVIOR_STOP_URI = "rom.optional.behavior.stop"  # [AM] p.19
AUDIO_PLAY_URI = "rom.actuator.audio.play"  # [AM] p.18
STAND = "BlocklyStand"
# A behavior that ends this fast did nothing: unknown name, or the robot is stuck (lab Nov 27:
# unknown names return OK in 0.2 s; after sitting down every behavior returned in 0.1 s).
QUICK_BEHAVIOR_S = 0.5
QUICK_BEHAVIOR_WARNING = "behavior ended at once: unknown name or robot stuck — check it"

PITCH_TEST_RAD = 0.17  # inside the documented +-0.1745 ([UBI] p.2)
PITCH_MOVE_MS = 800
PITCH_HOLD_S = 1.5
AUDIOPLAY_S = 1.5
QUESTION_PITCH = "  Did the robot look DOWN? [y/n] "
QUESTION_MOVE = "  OK on the robot? [y/n/s=skip/q=quit] "
QUESTION_AUDIO = "  Did you hear it from the ROBOT? [y/n] "
MOVE_ANSWERS = {"y": "y", "n": "n", "s": "skip", "q": "quit"}
YES_NO = {"y": "y", "n": "n"}
VALUE_CHARS = 200

Ask = Callable[[str], Awaitable[str]]


class RidkSession(Protocol):
    async def call(self, uri: str, **kwargs: Any) -> Any: ...


@dataclass(frozen=True)
class StepResult:
    name: str
    uri: str
    ok: bool
    elapsed_ms: int
    error: str | None = None
    timed_out: bool = False
    value: str | None = None  # what the robot answered (shortened), to learn the API
    answer: str | None = None  # what the person watching said (y / n / skip / quit)
    raw: Any = None  # the full answer (info step), saved in the report
    warning: str | None = None  # e.g. a behavior that ended at once (moves step)


async def ask_terminal(question: str) -> str:
    """``input()`` in a daemon thread: the WAMP connection stays alive while we wait, and an
    unanswered question never keeps the program from exiting."""
    loop = asyncio.get_running_loop()
    answer: asyncio.Future[str] = loop.create_future()

    def deliver(text: str) -> None:
        if not answer.done():
            answer.set_result(text)

    def read() -> None:
        try:
            text = input(question)
        except (EOFError, KeyboardInterrupt):
            text = "q"
        with contextlib.suppress(RuntimeError):  # the loop is already closed: nobody waits
            loop.call_soon_threadsafe(deliver, text)

    threading.Thread(target=read, daemon=True).start()
    return await answer


@dataclass
class LabContext:
    call_timeout_s: float
    emit: Callable[[str], None] = print
    ask: Ask = ask_terminal
    moves: Mapping[str, tuple[MoveStep, ...]] = field(default_factory=dict)
    rest: MoveStep | None = None  # the end of the moves step: arms back to the rest pose
    interrupt: asyncio.Event | None = None  # set = Ctrl+C (None: the moves step makes its own)


# --- small helpers ------------------------------------------------------------------------------


async def _call(
    session: RidkSession, name: str, uri: str, timeout_s: float, /, **kw: Any
) -> StepResult:
    """One timed call. Positional-only: a RidK argument may itself be ``name`` (behavior.play)."""
    outcome = await timed_call(lambda: session.call(uri, **kw), timeout_s)
    return StepResult(
        name=name,
        uri=uri,
        ok=outcome.ok,
        elapsed_ms=outcome.elapsed_ms,
        error=outcome.error,
        timed_out=outcome.timed_out,
        value=_short(outcome.value) if outcome.ok else None,
        raw=outcome.value if outcome.ok else None,
    )


async def _ask_until_valid(lab: LabContext, question: str, valid: Mapping[str, str]) -> str:
    while True:
        text = (await lab.ask(question)).strip().lower()
        if text[:1] in valid:
            return valid[text[:1]]
        lab.emit(f"  please answer one of: {', '.join(valid)}")


def _short(value: Any) -> str | None:
    return None if value is None else repr(value)[:VALUE_CHARS]


def describe(result: StepResult, what: str) -> str:
    status = "ok  " if result.ok else ("TIME" if result.timed_out else "FAIL")
    detail = result.error or (f"-> {result.value}" if result.value else "")
    if result.answer is not None:
        detail = f"{detail}  [watcher: {result.answer}]".strip()
    if result.warning is not None:
        detail = f"{detail}  WARNING: {result.warning}".strip()
    return f"  [{status}] {result.name:<10} {result.elapsed_ms:>6} ms  {what}  {detail}".rstrip()


def _strip_raw(result: StepResult) -> StepResult:
    return replace(result, raw=None)


# --- info ---------------------------------------------------------------------------------------


def names_in(value: Any) -> list[str]:
    """Every string in a nested answer (dict keys too), in order, without repeats."""
    found: dict[str, None] = {}

    def walk(item: Any) -> None:
        if isinstance(item, str):
            found.setdefault(item, None)
        elif isinstance(item, Mapping):
            for key, inner in item.items():
                walk(key)
                walk(inner)
        elif isinstance(item, (list, tuple, set, frozenset)):
            for inner in item:
                walk(inner)

    walk(value)
    return list(found)


def matching_behaviors(info: Any, keywords: Sequence[str] = BEHAVIOR_KEYWORDS) -> list[str]:
    """The names in the behavior list that contain one of ``keywords`` (case-insensitive)."""
    return [name for name in names_in(info) if any(k in name.lower() for k in keywords)]


async def run_info(session: RidkSession, lab: LabContext) -> list[StepResult]:
    results: list[StepResult] = []
    for uri in INFO_URIS:
        result = await _call(session, "info", uri, lab.call_timeout_s)
        results.append(result)
        lab.emit(describe(_strip_raw(result), uri))
        if uri == BEHAVIOR_INFO_URI and result.ok:
            everything = names_in(result.raw)
            hits = matching_behaviors(result.raw)
            lab.emit(f"  {len(everything)} names in the behavior list (all in the report).")
            lab.emit(f"  Matching {', '.join(BEHAVIOR_KEYWORDS)}:")
            for name in hits or ["(none)"]:
                lab.emit(f"    {name}")
    return results


# --- pitch --------------------------------------------------------------------------------------


def _pitch_frames(value: float) -> dict[str, Any]:
    return {"frames": [{"time": PITCH_MOVE_MS, "data": {"body.head.pitch": value}}], "force": True}


async def run_pitch(session: RidkSession, lab: LabContext) -> list[StepResult]:
    """Which sign of body.head.pitch is DOWN? Two poses, one question each."""
    timeout_s = max(lab.call_timeout_s, PITCH_MOVE_MS / 1000 + 10)
    results: list[StepResult] = []
    looked_down: dict[str, str] = {}
    for label, value in (("+", PITCH_TEST_RAD), ("-", -PITCH_TEST_RAD)):
        name = f"pitch{label}{PITCH_TEST_RAD:g}"
        result = await _call(session, name, MOTOR_URI, timeout_s, **_pitch_frames(value))
        if result.ok:
            await asyncio.sleep(PITCH_HOLD_S)
            answer = await _ask_until_valid(lab, QUESTION_PITCH, YES_NO)
            looked_down[label] = answer
            result = replace(result, answer=answer)
        results.append(result)
        lab.emit(describe(result, f"head pitch {value:+g} rad"))
    back = await _call(session, "pitch0", MOTOR_URI, timeout_s, **_pitch_frames(0.0))
    results.append(back)
    lab.emit(describe(back, "head pitch back to 0"))
    sign = {("y", "n"): "+ = DOWN", ("n", "y"): "- = DOWN"}.get(
        (looked_down.get("+", "?"), looked_down.get("-", "?")), "unclear: try again"
    )
    results.append(StepResult("pitch_sign", MOTOR_URI, True, 0, value=sign))
    lab.emit(f"  head pitch sign: {sign}")
    return results


# --- moves --------------------------------------------------------------------------------------


@contextlib.contextmanager
def ctrl_c_sets(event: asyncio.Event) -> Iterator[None]:
    """While inside: Ctrl+C sets ``event`` instead of stopping the program (main thread only),
    so the robot can be stopped and stood up before the report is written."""
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    loop = asyncio.get_running_loop()
    previous = signal.getsignal(signal.SIGINT)

    def handler(_signum: int, _frame: Any) -> None:
        loop.call_soon_threadsafe(event.set)

    signal.signal(signal.SIGINT, handler)
    try:
        yield
    finally:
        signal.signal(signal.SIGINT, previous)


async def _unless(interrupt: asyncio.Event, work: Awaitable[Any]) -> tuple[bool, Any]:
    """(interrupted, result): ``work`` is cancelled if Ctrl+C comes first."""
    task = asyncio.ensure_future(work)
    stop = asyncio.ensure_future(interrupt.wait())
    try:
        await asyncio.wait({task, stop}, return_when=asyncio.FIRST_COMPLETED)
    finally:
        stop.cancel()
    if task.done():
        return False, task.result()
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
    return True, None


async def play_move(
    session: RidkSession, name: str, steps: Sequence[MoveStep], call_timeout_s: float
) -> StepResult:
    """Play the steps like the body does (each takes at least its own length). Behaviors that
    end in under ``QUICK_BEHAVIOR_S`` are named in the result's ``warning``."""
    start = time.perf_counter()
    uris = ",".join(dict.fromkeys(step.call()[0] for step in steps))
    quick: list[str] = []
    for index, step in enumerate(steps, start=1):
        step_start = time.perf_counter()
        uri, kwargs = step.call()
        outcome = await timed_call(
            lambda uri=uri, kwargs=kwargs: session.call(uri, **kwargs),
            step.timeout_s(call_timeout_s),
        )
        if not outcome.ok:
            error = f"step {index}: {outcome.error}"
            elapsed = elapsed_ms_since(start)
            return StepResult(f"move:{name}", uris, False, elapsed, error, outcome.timed_out)
        if step.behavior is not None and outcome.elapsed_ms < QUICK_BEHAVIOR_S * 1000:
            quick.append(f"{step.behavior} ({outcome.elapsed_ms} ms)")
        if (left_s := step.duration_s - (time.perf_counter() - step_start)) > 0:
            await asyncio.sleep(left_s)
    warning = f"{QUICK_BEHAVIOR_WARNING}: {', '.join(quick)}" if quick else None
    return StepResult(f"move:{name}", uris, True, elapsed_ms_since(start), warning=warning)


async def run_moves(session: RidkSession, lab: LabContext) -> list[StepResult]:
    """Each lab move once, with a verdict from the person watching. Always ends standing."""
    if not lab.moves:
        lab.emit("  no lab moves to try (alpha_mini.yaml -> lab_moves)")
        return []
    interrupt = lab.interrupt or asyncio.Event()
    results: list[StepResult] = []
    with ctrl_c_sets(interrupt) if lab.interrupt is None else contextlib.nullcontext():
        try:
            await _try_moves(session, lab, interrupt, results)
        finally:
            results += await _stop_and_stand(session, lab)
    return results


async def _try_moves(
    session: RidkSession, lab: LabContext, interrupt: asyncio.Event, results: list[StepResult]
) -> None:
    lab.emit("  Watch the robot. Ctrl+C stops it safely at any time.")
    for name, steps in lab.moves.items():
        lab.emit(f"  --> {name}")
        stopped, played = await _unless(
            interrupt, play_move(session, name, steps, lab.call_timeout_s)
        )
        if stopped:
            results.append(StepResult(f"move:{name}", MOTOR_URI, False, 0, "interrupted (Ctrl+C)"))
            lab.emit("  interrupted: stopping the robot")
            return
        if played.warning is not None:
            lab.emit(f"  WARNING {name}: {played.warning}")
        stopped, answer = await _unless(
            interrupt, _ask_until_valid(lab, QUESTION_MOVE, MOVE_ANSWERS)
        )
        result = replace(played, answer="quit" if stopped else answer)
        results.append(result)
        lab.emit(describe(result, "lab move"))
        if stopped or answer == "quit":
            return


async def _stop_and_stand(session: RidkSession, lab: LabContext) -> list[StepResult]:
    """Stop motors and behavior ([AM] p.17, p.19: the robot may wobble), stand up, then the
    rest pose (BlocklyStand does not reset the arms when the robot already stands)."""
    results = [
        await _call(session, "stop_motor", MOTOR_STOP_URI, lab.call_timeout_s),
        await _call(session, "stop_behav", BEHAVIOR_STOP_URI, lab.call_timeout_s),
        await _call(session, "stand", BEHAVIOR_URI, lab.call_timeout_s, name=STAND),
    ]
    if lab.rest is not None:
        uri, kwargs = lab.rest.call()
        timeout_s = lab.rest.timeout_s(lab.call_timeout_s)
        results.append(await _call(session, "rest", uri, timeout_s, **kwargs))
    for result in results:
        lab.emit(describe(result, "end of the moves: stop, then stand"))
    return results


# --- audioplay ----------------------------------------------------------------------------------


def lab_sound() -> SpeechAudio:
    """A 1.5 s babble (24 kHz mono, like our TTS), deterministic."""
    return babble("." * round(AUDIOPLAY_S * CHARS_PER_S))


async def run_audioplay(session: RidkSession, lab: LabContext) -> list[StepResult]:
    """Bare 44.1 kHz stereo samples first; if not heard, the same as a .wav file."""
    sound = lab_sound()
    timeout_s = max(lab.call_timeout_s, sound.duration_s + 10)
    results: list[StepResult] = []
    variants = (("audioplay", robot_pcm(sound)), ("audio_wav", robot_wav(sound)))
    for name, data in variants:
        result = await _call(
            session, name, AUDIO_PLAY_URI, timeout_s, data=data, rate=ROBOT_AUDIO_RATE, sync=True
        )
        if result.ok:
            result = replace(result, answer=await _ask_until_valid(lab, QUESTION_AUDIO, YES_NO))
        results.append(result)
        lab.emit(describe(result, f"{len(data)} bytes over WAMP ({name})"))
        if result.answer == "y":
            break
    return results


LAB_STEPS: dict[str, Callable[[RidkSession, LabContext], Awaitable[list[StepResult]]]] = {
    "info": run_info,
    "pitch": run_pitch,
    "moves": run_moves,
    "audioplay": run_audioplay,
}
