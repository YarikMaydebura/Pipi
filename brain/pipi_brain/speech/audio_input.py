"""Listening: microphone frames -> audio gate -> VAD -> segmenter -> one Utterance.

Barge-in (``watch_for_barge_in``): while Pipi speaks, the same microphone is read WITHOUT the
gate and every frame goes to a ``BargeInDetector`` (``barge_in.py``). When it triggers, the
participant's speech so far (plus the pre-roll) becomes the start of an utterance, and the next
``listen`` continues that utterance instead of starting fresh, so their first words are kept.
Only one of the two reads the microphone at a time: ``watch_for_barge_in`` returns None at once
while ``listen`` runs, and stops reading as soon as a ``listen`` starts.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable

from pipi_brain.speech.audio_gate import AudioGate
from pipi_brain.speech.audio_utils import rms_dbfs
from pipi_brain.speech.barge_in import BargeInDecision, BargeInDetector
from pipi_brain.speech.base import AudioFrame, Microphone, Utterance, VoiceActivityDetector
from pipi_brain.speech.segmenter import UtteranceSegmenter

BARGE_IN_HISTORY_FRAMES = 200  # ~6 s of frames kept while watching (the trigger needs < 1 s)


class AudioInput:
    def __init__(
        self,
        *,
        microphone: Microphone,
        vad: VoiceActivityDetector,
        segmenter: UtteranceSegmenter,
        gate: AudioGate,
        frame_timeout_s: float,
    ) -> None:
        self.microphone = microphone
        self.vad = vad
        self._segmenter = segmenter
        self._gate = gate
        self._frame_timeout_s = frame_timeout_s
        self._listening = False
        self._carry_closings: int | None = None  # set = a barge-in utterance is under way

    async def listen(
        self,
        start_timeout_s: float | None,
        on_speech_start: Callable[[], None] | None = None,
    ) -> Utterance | None:
        """Wait for one utterance.

        Returns None if nobody starts speaking within ``start_timeout_s`` (measured in audio
        time, from the first accepted frame). Once speech has started we wait for its end;
        ``vad.max_utterance_s`` bounds that. Raises MicrophoneError if the mic stops.
        A barge-in that is still under way is continued (its frames skip the gate).
        """
        self._listening = True
        try:
            return await self._listen(start_timeout_s, on_speech_start)
        finally:
            self._listening = False

    async def _listen(
        self, start_timeout_s: float | None, on_speech_start: Callable[[], None] | None
    ) -> Utterance | None:
        carrying = self._take_carry()
        if carrying:
            if on_speech_start:
                on_speech_start()
        else:
            self.microphone.drain()  # audio from before we started listening is stale
            self.vad.reset()
            self._segmenter.reset()
        first_frame_at: float | None = None

        while True:
            frame = await self.microphone.read_frame(self._frame_timeout_s)
            carrying = carrying and self._segmenter.in_speech
            if not carrying and not self._gate.accepts(frame.captured_at):
                continue
            if first_frame_at is None:
                first_frame_at = frame.captured_at
            was_in_speech = self._segmenter.in_speech
            utterance = self._segmenter.push(frame, self.vad.speech_probability(frame.samples))
            if utterance is not None:
                return utterance
            if self._segmenter.in_speech and not was_in_speech and on_speech_start:
                on_speech_start()
            timed_out = (
                start_timeout_s is not None
                and frame.captured_at - first_frame_at >= start_timeout_s
            )
            if timed_out and not self._segmenter.in_speech:
                return None

    def _take_carry(self) -> bool:
        """True if a barge-in utterance is under way and Pipi has not started a new line since."""
        closings, self._carry_closings = self._carry_closings, None
        return (
            closings is not None and closings == self._gate.closings and self._segmenter.in_speech
        )

    async def watch_for_barge_in(self, detector: BargeInDetector) -> BargeInDecision | None:
        """Read the microphone while Pipi speaks until ``detector`` triggers (cancel to stop).

        None = cannot watch now (someone is listening). Raises MicrophoneError.
        """
        if self._listening:
            return None
        self._carry_closings = None
        self.microphone.drain()  # frames from before this playback are not its echo
        self.vad.reset()
        self._segmenter.reset()
        history: deque[tuple[AudioFrame, bool]] = deque(maxlen=BARGE_IN_HISTORY_FRAMES)
        pushed = 0
        while not self._listening:
            frame = await self.microphone.read_frame(self._frame_timeout_s)
            speech = self._segmenter.is_speech(self.vad.speech_probability(frame.samples))
            history.append((frame, speech))
            decision = detector.push(rms_dbfs(frame.samples), speech)
            pushed += 1
            if decision is not None:
                self._carry(history, pushed, decision)
                return decision
        return None

    def _carry(
        self, history: deque[tuple[AudioFrame, bool]], pushed: int, decision: BargeInDecision
    ) -> None:
        """Keep the participant's speech (and the pre-roll before it) for the next ``listen``."""
        first_kept = decision.speech_started_index - self._segmenter.pre_roll_frames
        oldest = pushed - len(history)
        kept = [item for index, item in enumerate(history, start=oldest) if index >= first_kept]
        self._segmenter.resume_with(
            [frame for frame, _ in kept], speech_frames=sum(1 for _, speech in kept if speech)
        )
        self._carry_closings = self._gate.closings
