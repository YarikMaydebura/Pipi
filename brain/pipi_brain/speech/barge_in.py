"""Barge-in: is the participant talking over Pipi? Pure decision logic, fully unit-tested.

The laptop microphone also hears Pipi's own voice (there is no echo cancellation), so "the VAD
hears speech" is not enough. The rule (config ``audio.barge_in``, docs/INTERACTION_FLOW.md §3):

1. Calibrate: the first ``calibrate_ms`` of THIS playback measure the echo, i.e. how loud
   Pipi's own voice is in the microphone right now (the loudest frame; never below
   ``floor_db``, so a quiet start or a robot far away does not make the bar too low).
   No barge-in is possible while calibrating.
2. After that a frame *counts* when the VAD says speech AND its level is at least
   ``margin_db`` above that echo level.
3. Barge-in when counting frames add up to ``min_speech_ms``. A frame that does not count
   takes one frame's worth off again (a leaky bucket): the short gaps between syllables do not
   reset the count, but a single loud click never adds up to a trigger.

``BargeInDetector`` gets one frame at a time (level in dBFS, speech yes/no) and returns a
``BargeInDecision`` the moment it triggers. It also remembers where the participant's speech
started (``speech_started_index``), so the listener can keep that audio as the beginning of
their turn.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class BargeInSettings:
    margin_db: float  # the participant must be this much louder than Pipi's echo
    floor_db: float  # the echo level is never assumed lower than this (dBFS)
    calibrate_ms: int  # echo measured during the first ms of each playback
    min_speech_ms: int  # this much loud speech (leaky count) = barge-in


@dataclass(frozen=True)
class BargeInDecision:
    after_ms: int  # how far into the playback the barge-in triggered
    echo_db: float  # Pipi's echo level measured while calibrating (dBFS)
    threshold_db: float  # max(echo, floor) + margin
    level_db: float  # average level of the frames that counted (dBFS)
    speech_started_index: int  # index (0 = first frame pushed) where the counting run began


class BargeInDetector:
    def __init__(self, settings: BargeInSettings, *, frame_ms: float) -> None:
        self._settings = settings
        self._frame_ms = frame_ms
        self._index = -1
        self._echo_db: float | None = None
        self._count_ms = 0.0
        self._run_start = 0
        self._run_levels: list[float] = []

    @property
    def calibrated(self) -> bool:
        return (self._index + 1) * self._frame_ms >= self._settings.calibrate_ms

    @property
    def threshold_db(self) -> float:
        echo = self._echo_db if self._echo_db is not None else self._settings.floor_db
        return max(echo, self._settings.floor_db) + self._settings.margin_db

    def push(self, level_db: float, speech: bool) -> BargeInDecision | None:
        """One frame of the microphone; a decision when the participant barges in."""
        self._index += 1
        if (self._index * self._frame_ms) < self._settings.calibrate_ms:
            self._echo_db = level_db if self._echo_db is None else max(self._echo_db, level_db)
            return None
        if speech and level_db >= self.threshold_db:
            if self._count_ms <= 0:
                self._run_start = self._index
                self._run_levels = []
            self._count_ms += self._frame_ms
            self._run_levels.append(level_db)
        else:
            self._count_ms = max(0.0, self._count_ms - self._frame_ms)
        if self._count_ms >= self._settings.min_speech_ms:
            return self._decision()
        return None

    def _decision(self) -> BargeInDecision:
        levels = self._run_levels or [self.threshold_db]
        return BargeInDecision(
            after_ms=round((self._index + 1) * self._frame_ms),
            echo_db=round(
                self._echo_db if self._echo_db is not None else self._settings.floor_db, 1
            ),
            threshold_db=round(self.threshold_db, 1),
            level_db=round(sum(levels) / len(levels), 1),
            speech_started_index=self._run_start,
        )


def decide(
    settings: BargeInSettings, frames: list[tuple[float, bool]], *, frame_ms: float
) -> BargeInDecision | None:
    """The whole decision for a list of (level dBFS, speech) frames (handy for tests/tuning)."""
    detector = BargeInDetector(settings, frame_ms=frame_ms)
    for level_db, speech in frames:
        decision = detector.push(level_db, speech)
        if decision is not None:
            return decision
    return None
