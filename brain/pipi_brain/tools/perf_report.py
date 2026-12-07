"""Speed and breakdown report for session logs: numbers only, never what anyone said.

Run (on the laptop that has the logs, from brain/):
    python -m pipi_brain.tools.perf_report ../logs/P01_<date-time> [../logs/P02_<...> ...]

Answers "why did it feel slow / why did it not understand me?" (SQ2) without exposing
participant data: the report never prints transcripts, guesses, WoZ notes, alert messages or
names, so its output can be pasted into chat or into the paper's notes. It reads only
``events.jsonl`` (``memory.json`` is never opened).

Sections: overview, phase durations, Pipi's reply speed (per body), how long bodies spent
speaking and moving (``speech_timing`` / ``motion_timing``, logged since Dec 7), understanding
problems, robustness, WoZ actions (command + reason, never the note) and games.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

SLOW_MS = 2500  # the study's target: participant stops talking -> Pipi speaks (SYSTEM_DESIGN §8)
VERY_SLOW_MS = 4000


@dataclass(frozen=True)
class Event:
    type: str
    phase: str | None
    body: str | None
    t_ms: int
    data: dict[str, Any]


@dataclass(frozen=True)
class Session:
    name: str
    events: tuple[Event, ...]
    skipped_lines: int

    def of(self, *types: str) -> list[Event]:
        return [e for e in self.events if e.type in types]


# --- loading -------------------------------------------------------------------------------


def load_session(folder: Path) -> Session:
    path = folder / "events.jsonl"
    if not path.is_file():
        raise FileNotFoundError(f"no events.jsonl in {folder}")
    events: list[Event] = []
    skipped = 0
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            event = _parse(line)
            if event is None:
                skipped += 1
            else:
                events.append(event)
    return Session(folder.name, tuple(events), skipped)


def _parse(line: str) -> Event | None:
    try:
        raw = json.loads(line)
    except json.JSONDecodeError:
        return None
    if not isinstance(raw, dict) or not isinstance(raw.get("type"), str):
        return None
    data = raw.get("data")
    t_ms = raw.get("t_rel_ms")
    return Event(
        type=raw["type"],
        phase=raw.get("phase"),
        body=raw.get("body"),
        t_ms=int(t_ms) if isinstance(t_ms, int | float) else 0,
        data=data if isinstance(data, dict) else {},
    )


# --- small helpers -------------------------------------------------------------------------


def _numbers(values: Iterable[Any]) -> list[float]:
    return [float(v) for v in values if isinstance(v, int | float) and not isinstance(v, bool)]


def _ms_stats(values: Iterable[Any]) -> str:
    """'n 12 · median 2.1 s · p90 3.4 s · max 5.0 s' (or 'none')."""
    numbers = sorted(_numbers(values))
    if not numbers:
        return "none"
    p90 = numbers[max(0, round(0.9 * len(numbers)) - 1)]
    return (
        f"n {len(numbers)} · median {_s(statistics.median(numbers))} · p90 {_s(p90)} · "
        f"max {_s(numbers[-1])}"
    )


def _s(ms: float) -> str:
    return f"{ms / 1000:.1f} s"


def _counts(counter: Counter[str]) -> str:
    if not counter:
        return "none"
    return ", ".join(f"{key} {count}" for key, count in counter.most_common())


def _field(event: Event, key: str) -> str:
    value = event.data.get(key)
    return str(value) if value is not None else "-"


# --- sections ------------------------------------------------------------------------------


def overview(s: Session) -> list[str]:
    start = next(iter(s.of("session_start")), None)
    end = next(iter(s.of("session_end")), None)
    users = [e for e in s.of("turn") if e.data.get("speaker") == "user"]
    inputs = Counter(_field(e, "input") for e in users)
    lines = [
        f"mode {_field(start, 'mode') if start else '-'} · robot body "
        f"{_field(start, 'robot_body') if start else '-'} · end "
        f"{_field(end, 'reason') if end else 'no session_end (cut off?)'}",
        f"duration {_s(end.data['duration_ms']) if end and 'duration_ms' in end.data else '-'}"
        f" · participant turns {len(users)} ({_counts(inputs)})",
    ]
    if start is not None:
        cues = start.data.get("cue_checklist")
        if isinstance(cues, dict):
            lines.append(
                f"cues: voice {cues.get('same_voice', '-')} · eyes {cues.get('same_eyes', '-')}"
            )
    if s.skipped_lines:
        lines.append(f"unreadable log lines skipped: {s.skipped_lines}")
    return lines


def phases(s: Session) -> list[str]:
    totals: dict[str, int] = {}
    changes = s.of("phase_change")
    for current, following in zip(changes, [*changes[1:], None], strict=True):
        phase = current.data.get("to")
        if not isinstance(phase, str):
            continue
        end_ms = following.t_ms if following is not None else (s.events[-1].t_ms if s.events else 0)
        totals[phase] = totals.get(phase, 0) + max(0, end_ms - current.t_ms)
    timer_ends = Counter(_field(e, "from") for e in changes if e.data.get("trigger") == "timer")
    woz_moves = Counter(_field(e, "from") for e in changes if e.data.get("trigger") == "woz")
    lines = [" · ".join(f"{p} {_s(ms)}" for p, ms in totals.items()) or "none"]
    lines.append(f"ended by its timer: {_counts(timer_ends)}")
    lines.append(f"moved on by the WoZ: {_counts(woz_moves)}")
    return lines


def replies(s: Session) -> list[str]:
    """Pipi's answers to something the participant said (turns that carry total_ms)."""
    answers = [
        e
        for e in s.of("turn")
        if e.data.get("speaker") == "pipi" and isinstance(e.data.get("total_ms"), int | float)
    ]
    lines = []
    by_body: dict[str, list[Event]] = defaultdict(list)
    for e in answers:
        by_body[e.body or "-"].append(e)
    for body, group in sorted(by_body.items()):
        totals = _numbers(e.data.get("total_ms") for e in group)
        slow = sum(1 for t in totals if t > SLOW_MS)
        very = sum(1 for t in totals if t > VERY_SLOW_MS)
        lines.append(f"{body}: wait for an answer {_ms_stats(totals)}")
        lines.append(
            f"  over {_s(SLOW_MS)}: {slow} · over {_s(VERY_SLOW_MS)}: {very} · "
            f"scripted fallback: {sum(1 for e in group if e.data.get('fallback_used'))}"
        )
        for part in ("stt_ms", "llm_ms", "tts_first_ms"):
            lines.append(f"  {part[:-3]}: {_ms_stats(e.data.get(part) for e in group)}")
    voiced = [e for e in s.of("turn") if e.data.get("speaker") == "user"]
    lines.append(f"participant speaking time: {_ms_stats(e.data.get('audio_ms') for e in voiced)}")
    return lines or ["none"]


def bodies_time(s: Session) -> list[str]:
    speech = s.of("speech_timing")
    motions = s.of("motion_timing")
    if not speech and not motions:
        return ["not in this log (speech_timing / motion_timing are logged since Dec 7)"]
    lines = []
    by_body: dict[str, list[Event]] = defaultdict(list)
    for e in speech:
        by_body[_field(e, "body")].append(e)
    for body, group in sorted(by_body.items()):
        spoken = _numbers(e.data.get("duration_ms") or e.data.get("elapsed_ms") for e in group)
        chars = _numbers(e.data.get("chars") for e in group)
        per_char = sum(spoken) / sum(chars) if chars and sum(chars) else 0.0
        lines.append(
            f"{body} speaking: {_ms_stats(spoken)} · in total {_s(sum(spoken))} · "
            f"{per_char:.0f} ms per character"
        )
    by_motion: dict[str, list[float]] = defaultdict(list)
    for e in motions:
        by_motion[_field(e, "motion")].extend(_numbers([e.data.get("elapsed_ms")]))
    if by_motion:
        total = sum(sum(v) for v in by_motion.values())
        lines.append(
            f"robot moves: {sum(len(v) for v in by_motion.values())}, in total {_s(total)}"
        )
        for name, values in sorted(by_motion.items(), key=lambda kv: -sum(kv[1])):
            lines.append(f"  {name}: {_ms_stats(values)}")
    return lines


def _tally(s: Session, event_type: str, key: str) -> str:
    """Counts of one field's values over all events of a type ('none' if there are none)."""
    return _counts(Counter(_field(e, key) for e in s.of(event_type)))


def understanding(s: Session) -> list[str]:
    return [
        f"'say that again' (clarification): {_tally(s, 'clarification', 'reason')}",
        f"speech-to-text errors: {len(s.of('stt_error'))}",
        f"silence re-prompts: {_tally(s, 'silence_reprompt', 'action')}",
        f"LLM errors: {_tally(s, 'llm_error', 'purpose')}",
        f"game choice understood by: {_tally(s, 'game_choice', 'method')}",
        f"barge-ins: {len(s.of('barge_in'))} · stop-talking (hush): {_tally(s, 'hush', 'source')}",
        f"time limit hit mid-exchange: {_tally(s, 'timer_grace', 'outcome')}",
    ]


def _migration(event: Event) -> str:
    result = "ok" if event.data.get("success") else "FAILED"
    duration = event.data.get("duration_ms")
    took = f" {_s(float(duration))}" if isinstance(duration, int | float) else ""
    return f"{_field(event, 'direction')} {result}{took}"


def robustness(s: Session) -> list[str]:
    migrations = [_migration(e) for e in s.of("migration") if e.data.get("stage") == "end"]
    errors = Counter(f"{_field(e, 'body')}/{_field(e, 'command')}" for e in s.of("body_error"))
    return [
        f"migrations: {', '.join(migrations) or 'none'}",
        f"body errors: {_counts(errors)}",
        f"body fallbacks: {_tally(s, 'body_fallback', 'fallback')}",
        f"audio errors: {_tally(s, 'audio_error', 'device')}",
        f"motions skipped: {len(s.of('motion_skipped'))} · phase errors: "
        f"{len(s.of('phase_error'))}",
        f"alerts: {_tally(s, 'alert', 'level')}",
    ]


def woz(s: Session) -> list[str]:
    actions = s.of("woz_action")
    if not actions:
        return ["none"]
    by_command = Counter(_field(e, "command") for e in actions)
    by_reason = Counter(_field(e, "reason") for e in actions)
    return [f"{len(actions)} actions: {_counts(by_command)}", f"reasons: {_counts(by_reason)}"]


def games(s: Session) -> list[str]:
    rounds: dict[str, list[Event]] = defaultdict(list)
    for e in s.of("game_round"):
        rounds[_field(e, "game")].append(e)
    lines = []
    for game, group in rounds.items():
        results = Counter(_field(e, "result") for e in group)
        lengths = [e.data.get("timings", {}).get("round_ms") for e in group]
        lines.append(
            f"{game}: {len(group)} rounds ({_counts(results)}) · round {_ms_stats(lengths)}"
        )
        wrong = _numbers(_wrong_guesses(e) for e in group)
        if wrong:
            hints = sum(1 for e in group if (e.data.get("inputs") or {}).get("hint_given"))
            reveal = Counter(
                str((e.data.get("inputs") or {}).get("reveal_reason"))
                for e in group
                if (e.data.get("inputs") or {}).get("reveal_reason")
            )
            lines.append(
                f"  wrong guesses per round: median {statistics.median(wrong):.0f}, max "
                f"{max(wrong):.0f} · hints {hints} · revealed because: {_counts(reveal)}"
            )
    fallbacks = Counter(f"{_field(e, 'game')} -> {_field(e, 'to')}" for e in s.of("game_fallback"))
    lines.append(f"game fallbacks: {_counts(fallbacks)}")
    return lines


def _wrong_guesses(event: Event) -> Any:
    value = (event.data.get("inputs") or {}).get("wrong_guesses")
    return len(value) if isinstance(value, list) else value


SECTIONS = (
    ("Overview", overview),
    ("Phases (time spent)", phases),
    ("Pipi's reply speed", replies),
    ("Time spent speaking and moving", bodies_time),
    ("Understanding", understanding),
    ("Robustness", robustness),
    ("Wizard-of-Oz", woz),
    ("Games", games),
)


def report(session: Session) -> str:
    out = [f"=== {session.name} ==="]
    for title, section in SECTIONS:
        out.append(f"\n{title}")
        out.extend(f"  {line}" for line in section(session))
    return "\n".join(out)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="perf_report",
        description="Speed and breakdown numbers from session logs (never what anyone said).",
    )
    parser.add_argument("folders", nargs="+", type=Path, help="session folder(s) in logs/")
    args = parser.parse_args(argv)
    status = 0
    for folder in args.folders:
        try:
            print(report(load_session(folder)), end="\n\n")
        except (OSError, UnicodeDecodeError) as exc:
            print(f"{folder}: cannot read the log ({exc})", file=sys.stderr)
            status = 1
    return status


if __name__ == "__main__":
    raise SystemExit(main())
