"""What ``Voice`` needs to stop Pipi mid-line: the barge-in policy and the line being spoken.

Two ways to stop a line early (docs/INTERACTION_FLOW.md §3):
- *hush*: the WoZ "Stop talking" button / ``/hush`` (any phase), or a click on Pipi on the
  screen while it speaks (only in the interruptible phases),
- *barge-in*: the participant talks over Pipi (only live replies in the interruptible phases,
  only with a microphone).
Both stop the speech on the body that is talking, drop the sentences not sent yet, and let the
phase go on (it normally listens next). They are logged as ``hush`` / ``barge_in``.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Protocol

from pipi_brain.bodies.base import Body
from pipi_brain.config import BargeInConfig
from pipi_brain.speech.barge_in import BargeInDecision, BargeInDetector, BargeInSettings


class BargeInListener(Protocol):
    """Reads the microphone while Pipi speaks (``AudioInput``; tests use a fake)."""

    async def watch_for_barge_in(self, detector: BargeInDetector) -> BargeInDecision | None:
        """The decision when the participant talks over Pipi; None = cannot watch now.

        Cancelled when the line ends. May raise MicrophoneError.
        """
        ...


@dataclass(frozen=True)
class BargeInPolicy:
    enabled: bool
    click_to_hush: bool
    phases: frozenset[str]
    settings: BargeInSettings
    frame_ms: float

    @classmethod
    def from_config(cls, config: BargeInConfig, *, frame_ms: float) -> BargeInPolicy:
        return cls(
            enabled=config.enabled,
            click_to_hush=config.click_to_hush,
            phases=frozenset(config.phases),
            settings=BargeInSettings(
                margin_db=config.margin_db,
                floor_db=config.floor_db,
                calibrate_ms=config.calibrate_ms,
                min_speech_ms=config.min_speech_ms,
            ),
            frame_ms=frame_ms,
        )

    def detector(self) -> BargeInDetector:
        return BargeInDetector(self.settings, frame_ms=self.frame_ms)


def can_stop_speech(body: Body) -> bool:
    """False for a body whose speech cannot be cut (the Alpha Mini's built-in voice)."""
    return bool(getattr(body, "can_stop_speech", True))


@dataclass
class SpeakingLine:
    """The line ``Voice`` is speaking right now (mutable: it changes while the line plays)."""

    body: Body | None
    parts: int  # sentences in this line
    sent: int = 0  # sentences handed to the body (or the laptop speaker) so far
    started_at: float | None = None  # clock time the first sentence went out
    local: bool = False  # playing on the laptop speaker (fallback)
    stop_source: str | None = None  # "woz" | "click" once someone asked Pipi to stop
    playing: asyncio.Event = field(default_factory=asyncio.Event)  # first sentence went out
    stop: asyncio.Event = field(default_factory=asyncio.Event)

    def mark_sent(self, now: float) -> None:
        self.sent += 1
        if self.started_at is None:
            self.started_at = now
            self.playing.set()
