"""Pipi speaking: text -> speech (cached for fixed lines) -> the active body, with fallbacks.

Rules (docs/INTERACTION_FLOW.md §3, SYSTEM_DESIGN.md §10):
- one speaker at a time: a lock, and every utterance is a safe point (never cut by WoZ),
- the microphone is gated while Pipi talks (half-duplex),
- fixed lines come from the TTS disk cache; lines with participant data are synthesized live,
- TTS failure -> captions only; body missing / refuses -> laptop speaker (``body_fallback``),
- every utterance is a ``turn`` event (with latencies) and is pushed to the WoZ panel,
- thinking eyes appear when a reply takes longer than ``thinking_delay_ms``,
- a LIVE reply (``split=True``) is spoken sentence by sentence: the first sentence is
  synthesized and sent as its own ``speak`` while the next ones are synthesized in the
  background, so Pipi starts talking sooner. Still ONE ``turn`` (whole text, ``parts``,
  ``tts_first_ms``) and ONE safe point for the whole reply; the gesture goes with the first
  sentence, each ``speak`` carries its own sentence (= its caption),
- a line can be stopped early (``phases/speaking.py``): ``hush`` (WoZ "Stop talking", a click
  on Pipi) and, for live replies in the conversational phases, barge-in (the participant talks
  over Pipi: ``speech/barge_in.py``). The body stops talking (or, for the Alpha Mini's
  built-in voice, which cannot be cut, only the next sentences are dropped:
  ``barge_in_unsupported``), ``say`` returns normally and the phase goes on (it listens next).
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass, replace
from typing import Any

from pipi_brain.bodies.base import NOT_CONNECTED, Body
from pipi_brain.bodies.manager import BodyManager
from pipi_brain.latency import TurnLatency
from pipi_brain.phases.clock import Clock, cancel_and_wait
from pipi_brain.phases.events import SessionEvents
from pipi_brain.phases.speaking import (
    BargeInListener,
    BargeInPolicy,
    SpeakingLine,
    can_stop_speech,
)
from pipi_brain.phases.timers import PauseState, SafePoints
from pipi_brain.protocol import Expression, Turn, TurnLatencies
from pipi_brain.resilience import CallOutcome, describe_error, elapsed_ms_since, timed_call
from pipi_brain.speech.audio_gate import AudioGate
from pipi_brain.speech.barge_in import BargeInDecision
from pipi_brain.speech.base import Speaker, SpeechAudio, TextToSpeech
from pipi_brain.speech.sentences import split_sentences
from pipi_brain.speech.tts_cache import CachedSpeech, TtsCache


@dataclass(frozen=True)
class SayMeta:
    line_id: str | None = None  # set for fixed lines
    expression: Expression = "idle"
    gesture: str = "none"
    fallback: str | None = None  # why a fallback line was used (llm_fallback, stt_error, ...)
    start: float | None = None  # perf_counter when the participant's input arrived
    stt_ms: int | None = None
    llm_ms: int | None = None
    llm_attempts: int | None = None
    source: str = "phase"  # "phase" or "woz"


@dataclass(frozen=True)
class VoiceSettings:
    tts_timeout_s: float
    playback_margin_s: float
    thinking_delay_s: float
    barge_in: BargeInPolicy | None = None  # None = never barge-in, never hush on click


class Voice:
    def __init__(
        self,
        *,
        tts: TextToSpeech,
        cache: TtsCache | None,
        speaker: Speaker,
        gate: AudioGate,
        bodies: BodyManager,
        events: SessionEvents,
        safe: SafePoints,
        pause: PauseState,
        clock: Clock,
        settings: VoiceSettings,
        on_spoken: Callable[[str], None],
        on_latency: Callable[[TurnLatency], None],
        emit: Callable[[str], None],
        phase: Callable[[], str] = lambda: "",
        listener: BargeInListener | None = None,
    ) -> None:
        self._tts = tts
        self._cache = cache
        self._speaker = speaker
        self._gate = gate
        self._bodies = bodies
        self._events = events
        self._safe = safe
        self._pause = pause
        self._clock = clock
        self._settings = settings
        self._on_spoken = on_spoken
        self._on_latency = on_latency
        self._emit = emit
        self._phase = phase
        self._listener = listener  # None = no microphone: no barge-in
        self._line: SpeakingLine | None = None
        self._lock = asyncio.Lock()
        self._prefetched: dict[str, asyncio.Task[CallOutcome[SpeechAudio]]] = {}
        self._parts: set[asyncio.Task[CachedSpeech]] = set()  # later sentences being synthesized
        self._thinking: asyncio.Task[None] | None = None

    # --- thinking eyes ------------------------------------------------------------------------

    def thinking_soon(self) -> None:
        """Show thinking eyes if Pipi has not started speaking within the delay."""
        self.cancel_thinking()
        self._thinking = asyncio.ensure_future(self._think_later())

    def cancel_thinking(self) -> None:
        if self._thinking is not None:
            self._thinking.cancel()
            self._thinking = None

    async def _think_later(self) -> None:
        await self._clock.sleep(self._settings.thinking_delay_s)
        await self._bodies.set_eyes("thinking")

    # --- speaking -----------------------------------------------------------------------------

    def prefetch(self, text: str) -> None:
        """Start synthesizing a live line early (kept in memory only), e.g. during a jump."""
        if text not in self._prefetched:
            self._prefetched[text] = asyncio.ensure_future(
                timed_call(lambda: self._tts.synthesize(text), self._settings.tts_timeout_s)
            )

    async def say(
        self,
        text: str,
        meta: SayMeta | None = None,
        *,
        body: Body | None = None,
        cacheable: bool = False,
        respect_pause: bool = True,
        split: bool = False,
        interruptible: bool = False,
    ) -> None:
        """Speak one line on ``body`` (default: the active body). Never raises.

        ``split=True`` (live LLM replies): several sentences are spoken one ``speak`` each,
        the next one synthesized while the previous one plays. Cached or prefetched lines are
        never split (their audio is already there).
        ``interruptible=True``: the participant may barge in (if the phase allows it).
        Every line can be stopped with ``hush``.
        """
        meta = meta or SayMeta()
        if respect_pause:
            await self._pause.wait_running()
        self.cancel_thinking()
        parts = self._parts_of(text) if split and not cacheable else [text]
        async with self._safe.critical(), self._lock:
            target = body if body is not None else self._bodies.active
            line = SpeakingLine(body=target, parts=len(parts))
            self._line = line
            try:
                work = self._speak(target, text, parts, meta, cacheable)
                await self._until_stopped(line, work, barge_in=self._may_barge_in(interruptible))
            finally:
                self._line = None

    async def _speak(
        self, target: Body | None, text: str, parts: list[str], meta: SayMeta, cacheable: bool
    ) -> None:
        if len(parts) > 1:
            await self._say_parts(target, text, parts, meta)
            return
        speech = await self._synthesize(text, cacheable)
        self._log_turn(text, meta, speech, target)
        self._on_spoken(text)
        await self._deliver(target, text, speech.audio, meta)

    # --- stopping a line early ----------------------------------------------------------------

    @property
    def speaking(self) -> bool:
        """True while a line is being said (its first sentence went out)."""
        return self._line is not None and self._line.playing.is_set()

    def hush(self, source: str, *, only_if_playing: bool = False) -> bool:
        """Stop the current line now (``source``: "woz" or "click"). False = nothing to stop.

        The phase is not changed: ``say`` returns as if the line had ended. Logged as ``hush``.
        """
        line = self._line
        if line is None or line.stop.is_set():
            return False
        if only_if_playing and not line.playing.is_set():
            return False
        line.stop_source = source
        line.stop.set()
        return True

    def click_hushes(self) -> bool:
        """Does a click on Pipi stop it in the current phase? (``audio.barge_in``)"""
        policy = self._settings.barge_in
        return policy is not None and policy.click_to_hush and self._phase() in policy.phases

    def _may_barge_in(self, interruptible: bool) -> bool:
        policy = self._settings.barge_in
        return (
            interruptible
            and policy is not None
            and policy.enabled
            and self._listener is not None
            and self._phase() in policy.phases
        )

    async def _until_stopped(
        self, line: SpeakingLine, work: Awaitable[None], *, barge_in: bool
    ) -> None:
        """Run ``work`` (speaking the line) until it ends, a hush, or a barge-in."""
        work_task = asyncio.ensure_future(work)
        stop_task = asyncio.ensure_future(line.stop.wait())
        watch_task = asyncio.ensure_future(self._watch(line)) if barge_in else None
        waits: set[asyncio.Future[Any]] = {work_task, stop_task}
        if watch_task is not None:
            waits.add(watch_task)
        try:
            while True:
                done, _ = await asyncio.wait(waits, return_when=asyncio.FIRST_COMPLETED)
                if work_task in done:
                    work_task.result()  # a bug in speaking is raised as before
                    return
                if watch_task is not None and watch_task in done:
                    decision = watch_task.result()
                    if decision is None:  # could not watch (mic busy or failed): just speak
                        waits.discard(watch_task)
                        continue
                    await self._interrupt(line, work_task, decision)
                    return
                await self._interrupt(line, work_task, None)
                return
        finally:
            await cancel_and_wait([task for task in (work_task, stop_task, watch_task) if task])

    async def _watch(self, line: SpeakingLine) -> BargeInDecision | None:
        """Listen for a barge-in from the moment the first sentence plays. Never raises."""
        policy, listener = self._settings.barge_in, self._listener
        if policy is None or listener is None:
            return None
        await line.playing.wait()
        try:
            return await listener.watch_for_barge_in(policy.detector())
        except Exception as exc:  # a broken mic must never break speaking
            self._events.log(
                "audio_error",
                {
                    "device": "microphone",
                    "error": describe_error(exc),
                    "fallback": "no_barge_in",
                },
            )
            return None

    async def _interrupt(
        self, line: SpeakingLine, work: asyncio.Future[None], decision: BargeInDecision | None
    ) -> None:
        """Stop speaking: no further sentences, silence the body, log ``hush`` / ``barge_in``."""
        await cancel_and_wait([work])  # pending sentences are cancelled with it
        self.cancel_thinking()
        source = "barge_in" if decision is not None else (line.stop_source or "woz")
        body = line.body
        data: dict[str, Any] = {
            "source": source,
            "after_ms": decision.after_ms if decision is not None else self._ms_into(line),
            "parts": line.parts,
            "parts_sent": line.sent,
            "parts_dropped": line.parts - line.sent,
        }
        if decision is not None:
            data.update(
                echo_db=decision.echo_db,
                threshold_db=decision.threshold_db,
                level_db=decision.level_db,
            )
        if line.local:
            self._speaker.stop()
            data["stopped"] = "local_speaker"
        elif body is not None and body.connected and line.sent > 0:
            if can_stop_speech(body):
                await self._bodies.stop_body(body)
                data["stopped"] = body.name
            else:
                data["stopped"] = None
                self._events.log(
                    "barge_in_unsupported",
                    {
                        "source": source,
                        "body": body.name,
                        "reason": "the built-in robot voice cannot be stopped mid-sentence",
                        "parts_dropped": line.parts - line.sent,
                    },
                )
        self._events.log("barge_in" if decision is not None else "hush", data)
        label = "talked over Pipi" if decision is not None else f"stop ({source})"
        self._emit(f"  [{label}: Pipi stops talking]")

    def _ms_into(self, line: SpeakingLine) -> int | None:
        if line.started_at is None:
            return None
        return round((self._clock.now() - line.started_at) * 1000)

    def stop(self) -> None:
        """Emergency stop: silence the laptop speaker and drop pending work."""
        self.cancel_thinking()
        for task in [*self._prefetched.values(), *self._parts]:
            task.cancel()
        self._prefetched.clear()
        self._speaker.stop()

    def _parts_of(self, text: str) -> list[str]:
        if text in self._prefetched:
            return [text]
        return split_sentences(text) or [text]

    async def _say_parts(
        self, target: Body | None, text: str, parts: list[str], meta: SayMeta
    ) -> None:
        """One reply, sentence by sentence (inside the caller's safe point and lock)."""
        first = await self._synthesize(parts[0], cacheable=False)
        rest = [
            asyncio.ensure_future(self._synthesize(part, cacheable=False)) for part in parts[1:]
        ]
        self._parts.update(rest)
        try:
            self._log_turn(text, meta, first, target, parts=len(parts))
            self._on_spoken(text)
            await self._deliver(target, parts[0], first.audio, meta)
            later = replace(meta, gesture="none")  # the gesture belongs to the first sentence
            for part, task in zip(parts[1:], rest, strict=True):
                speech = await task
                await self._deliver(target, part, speech.audio, later)
        finally:
            self._parts.difference_update(rest)
            await cancel_and_wait(rest)

    async def _synthesize(self, text: str, cacheable: bool) -> CachedSpeech:
        task = self._prefetched.pop(text, None)
        if task is not None:
            outcome = await task
            speech = CachedSpeech(outcome.value, False, outcome.elapsed_ms, outcome.error)
        elif cacheable and self._cache is not None:
            speech = await self._cache.get(text)
        else:
            outcome = await timed_call(
                lambda: self._tts.synthesize(text), self._settings.tts_timeout_s
            )
            speech = CachedSpeech(
                outcome.value, False, outcome.elapsed_ms, outcome.error, outcome.timed_out
            )
        if speech.audio is None:
            self._events.log(
                "tts_error",
                {
                    "error": speech.error or "no audio",
                    "timed_out": speech.timed_out,
                    "fallback": "captions_only",
                },
            )
        return speech

    def _log_turn(
        self,
        text: str,
        meta: SayMeta,
        speech: CachedSpeech,
        target: Body | None,
        *,
        parts: int = 1,
    ) -> None:
        """``speech`` = the (first) part's audio: Pipi starts talking once that is ready."""
        data: dict[str, Any] = {
            "speaker": "pipi",
            "text": text,
            "tts_ms": speech.elapsed_ms,
            "tts_first_ms": speech.elapsed_ms,
            "parts": parts,
            "tts_cached": speech.from_cache,
            "expression": meta.expression,
            "gesture": meta.gesture,
            "fallback_used": meta.fallback,
            "audio": speech.audio is not None,
            "source": meta.source,
        }
        if meta.line_id is not None:
            data["line_id"] = meta.line_id
        latencies: TurnLatencies | None = None
        if meta.start is not None:
            latency = TurnLatency(
                meta.stt_ms, meta.llm_ms, speech.elapsed_ms, elapsed_ms_since(meta.start)
            )
            self._on_latency(latency)
            data.update(stt_ms=meta.stt_ms, llm_ms=meta.llm_ms, total_ms=latency.total_ms)
            if meta.llm_attempts is not None:
                data["llm_attempts"] = meta.llm_attempts
            latencies = TurnLatencies(
                stt_ms=meta.stt_ms,
                llm_ms=meta.llm_ms,
                tts_ms=speech.elapsed_ms,
                total_ms=latency.total_ms,
            )
        self._events.log("turn", data, body=target.name if target is not None else None)
        self._events.push(Turn(speaker="pipi", text=text, latencies=latencies))
        self._emit(f"Pipi: {text}")

    def _mark_sent(self, *, local: bool = False, again: bool = False) -> None:
        """The current line's next sentence goes out (``again``: the same one, on the laptop
        speaker after the body refused it)."""
        line = self._line
        if line is None:
            return
        line.local = local
        if not again:
            line.mark_sent(self._clock.now())

    async def _deliver(
        self, body: Body | None, text: str, audio: SpeechAudio | None, meta: SayMeta
    ) -> None:
        tried = body is not None and body.connected
        if body is not None and body.connected:
            if meta.gesture != "none":
                await self._bodies.play_motion(meta.gesture, body=body.name)
            gate: AbstractContextManager[None] = (
                self._gate.speaking() if audio is not None else nullcontext()
            )
            with gate:
                self._mark_sent()
                result = await body.speak(text, audio, meta.expression)
            if result.delivered:
                self._log_speech_timing(body.name, text, result.duration_ms, result.elapsed_ms)
                return
            error = result.error
        else:
            error = NOT_CONNECTED if body is not None else "no active body"
        fallback = "local_speaker" if audio is not None else "captions_only"
        self._events.log(
            "body_fallback",
            {
                "body": body.name if body is not None else None,
                "action": "speak",
                "error": error,
                "fallback": fallback,
            },
        )
        if audio is not None:
            await self._play(audio, again=tried)

    def _log_speech_timing(
        self, body: str, text: str, duration_ms: int | None, elapsed_ms: int
    ) -> None:
        """How long one spoken line took on a body (pace analysis, ``tools.perf_report``).
        Only the length of the text is logged, never the text itself (that is in ``turn``)."""
        self._events.log(
            "speech_timing",
            {
                "body": body,
                "chars": len(text),
                "duration_ms": duration_ms,
                "elapsed_ms": elapsed_ms,
            },
            body=body,
        )

    async def _play(self, audio: SpeechAudio, *, again: bool = False) -> None:
        timeout_s = audio.duration_s + self._settings.playback_margin_s
        self._mark_sent(local=True, again=again)
        with self._gate.speaking():
            outcome = await timed_call(lambda: self._speaker.play(audio), timeout_s)
            if outcome.timed_out:
                self._speaker.stop()
        if not outcome.ok:
            self._events.log(
                "audio_error",
                {"device": "speaker", "error": outcome.error, "fallback": "captions_only"},
            )
