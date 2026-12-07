"""tools/perf_report: speed and breakdown numbers from a session log, never what was said."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from pipi_brain.tools.perf_report import load_session, main, report

SECRET = "Lenaxyz"  # stands for anything a participant said or a name: must never be printed


def event(
    t_ms: int, type_: str, data: dict[str, Any], *, phase: str = "CHAT", body: str | None = None
) -> dict[str, Any]:
    return {"t_rel_ms": t_ms, "phase": phase, "body": body, "type": type_, "data": data}


def pipi_turn(t_ms: int, total_ms: int, body: str = "alpha_mini") -> dict[str, Any]:
    data = {
        "speaker": "pipi",
        "text": f"Hi {SECRET}!",
        "total_ms": total_ms,
        "stt_ms": 400,
        "llm_ms": 1200,
        "tts_first_ms": 500,
        "fallback_used": False,
    }
    return event(t_ms, "turn", data, body=body)


def write_log(folder: Path, events: list[dict[str, Any]], *, garbage: bool = False) -> Path:
    folder.mkdir(parents=True)
    lines = [json.dumps(e) for e in events]
    if garbage:
        lines.insert(1, "{not json")
    (folder / "events.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return folder


EVENTS = [
    event(
        0,
        "session_start",
        {
            "mode": "study",
            "robot_body": "alpha_mini",
            "cue_checklist": {"same_voice": "builtin_robot", "same_eyes": "none"},
        },
        phase="SETUP",
    ),
    event(1000, "phase_change", {"from": "SETUP", "to": "GREETING", "trigger": "woz"}),
    event(61000, "phase_change", {"from": "GREETING", "to": "CHAT", "trigger": "timer"}),
    event(
        62000,
        "turn",
        {"speaker": "user", "text": f"I am {SECRET}", "input": "voice", "audio_ms": 1800},
    ),
    pipi_turn(63000, 2000),
    pipi_turn(66000, 3000),
    pipi_turn(70000, 4500),
    pipi_turn(75000, 1500, body="desktop_pet"),
    event(
        76000,
        "speech_timing",
        {"body": "alpha_mini", "chars": 40, "duration_ms": 5200, "elapsed_ms": 5200},
    ),
    event(
        77000, "motion_timing", {"body": "alpha_mini", "motion": "act_kungfu", "elapsed_ms": 2900}
    ),
    event(78000, "clarification", {"reason": "empty_transcript"}),
    event(78100, "clarification", {"reason": "empty_transcript"}),
    event(79000, "silence_reprompt", {"waited_s": 12, "action": "reprompt"}),
    event(
        80000,
        "migration",
        {"direction": "out", "stage": "end", "success": True, "duration_ms": 7200},
    ),
    event(
        81000,
        "woz_action",
        {"command": "next_phase", "reason": "timing", "free_text": SECRET, "ok": True},
    ),
    event(82000, "alert", {"level": "error", "message": f"robot lost while {SECRET} talked"}),
    event(83000, "game_choice", {"heard": SECRET, "game": "staring", "method": "keyword"}),
    event(
        84000,
        "game_round",
        {
            "game": "crocodile_robot",
            "result": "guessed",
            "inputs": {
                "word": "bird",
                "guesses": [{"text": SECRET}],
                "wrong_guesses": 3,
                "hint_given": True,
            },
            "timings": {"round_ms": 30000},
        },
    ),
    event(90000, "session_end", {"reason": "completed", "duration_ms": 90000}, phase="END"),
]


def test_report_has_the_numbers(tmp_path: Path) -> None:
    text = report(load_session(write_log(tmp_path / "P01_x", EVENTS)))
    assert "mode study · robot body alpha_mini · end completed" in text
    assert "voice builtin_robot · eyes none" in text
    assert "GREETING 60.0 s" in text and "ended by its timer: GREETING 1" in text
    assert "alpha_mini: wait for an answer n 3 · median 3.0 s" in text
    assert "over 2.5 s: 2 · over 4.0 s: 1" in text
    assert "desktop_pet: wait for an answer n 1" in text
    assert "alpha_mini speaking: n 1 · median 5.2 s" in text and "130 ms per character" in text
    assert "act_kungfu: n 1 · median 2.9 s" in text
    assert "'say that again' (clarification): empty_transcript 2" in text
    assert "migrations: out ok 7.2 s" in text
    assert "1 actions: next_phase 1" in text and "reasons: timing 1" in text
    assert "crocodile_robot: 1 rounds (guessed 1)" in text
    assert "wrong guesses per round: median 3, max 3 · hints 1" in text


def test_report_never_prints_what_anyone_said(tmp_path: Path) -> None:
    text = report(load_session(write_log(tmp_path / "P01_x", EVENTS)))
    assert SECRET not in text
    assert "bird" not in text  # not even the game's word: the report is about speed, not content


def test_old_logs_without_timing_events_say_so(tmp_path: Path) -> None:
    old = [e for e in EVENTS if e["type"] not in {"speech_timing", "motion_timing"}]
    text = report(load_session(write_log(tmp_path / "P01_old", old)))
    assert "not in this log (speech_timing / motion_timing are logged since Dec 7)" in text


def test_unreadable_lines_are_skipped_and_counted(tmp_path: Path) -> None:
    session = load_session(write_log(tmp_path / "P01_x", EVENTS, garbage=True))
    assert session.skipped_lines == 1 and len(session.events) == len(EVENTS)
    assert "unreadable log lines skipped: 1" in report(session)


def test_main_prints_each_folder_and_fails_on_a_missing_one(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    good = write_log(tmp_path / "P01_x", EVENTS)
    assert main([str(good)]) == 0
    assert "=== P01_x ===" in capsys.readouterr().out
    assert main([str(tmp_path / "nope")]) == 1
    assert "cannot read the log" in capsys.readouterr().err
