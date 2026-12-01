"""Faster first audio: live replies spoken sentence by sentence, and the thinking filler."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TypeVar

from pipi_brain.config import LoadedConfig
from pipi_brain.dialogue.content import DialogueContent
from pipi_brain.fakes import FakeBody, FakeTextToSpeech
from pipi_brain.phases.voice import SayMeta
from pipi_brain.speech.base import SpeechAudio

from .session_harness import REAL_TIMEOUT_S, Session, make_session, turn
from .test_session_flow import happy

T = TypeVar("T")
REPLY = "Nice to meet you, Lena! What do you do for fun?"
PARTS = ["Nice to meet you, Lena!", "What do you do for fun?"]


async def run(s: Session, work: Awaitable[T]) -> T:
    """Await ``work`` with virtual time running."""
    jumper = asyncio.ensure_future(s.clock.autojump())
    try:
        return await asyncio.wait_for(work, REAL_TIMEOUT_S)
    finally:
        jumper.cancel()


def pipi_turns(s: Session) -> list[dict[str, Any]]:
    return [d for d in s.data("turn") if d["speaker"] == "pipi"]


@dataclass
class LoggedTts(FakeTextToSpeech):
    """Writes ("tts", text) into a shared log; ``slow`` texts take that many real seconds."""

    log: list[tuple[str, str]] = field(default_factory=list)
    slow: dict[str, float] = field(default_factory=dict)
    fail: set[str] = field(default_factory=set)
    cancelled: list[str] = field(default_factory=list)

    async def synthesize(self, text: str) -> SpeechAudio:
        self.log.append(("tts", text))
        try:
            await asyncio.sleep(self.slow.get(text, 0.0))
        except asyncio.CancelledError:
            self.cancelled.append(text)
            raise
        if text in self.fail:
            raise RuntimeError("tts down")
        return await super().synthesize(text)


class SlowSpeakBody(FakeBody):
    """Each speak takes a little real time and is logged as start/end in a shared log."""

    def __init__(self, log: list[tuple[str, str]], **kw: Any) -> None:
        super().__init__(**kw)
        self._log = log

    async def speak(self, text: str, audio: Any, expression: Any = "idle") -> Any:
        self._log.append(("speak_start", text))
        await asyncio.sleep(0.01)
        result = await super().speak(text, audio, expression)
        self._log.append(("speak_end", text))
        return result


def session_with(
    loaded: LoadedConfig, content: DialogueContent, tmp_path: Path, tts: LoggedTts, **kw: Any
) -> Session:
    s = make_session(loaded, content, tmp_path, **kw)
    s.ctl.voice._tts = tts  # the Voice's live TTS (tests swap in a logging fake)
    s.tts = tts
    return s


# --- sentence by sentence --------------------------------------------------------------------


async def test_live_reply_is_spoken_sentence_by_sentence(
    dev_config: LoadedConfig, dialogue_content: DialogueContent, tmp_path: Path
) -> None:
    s = make_session(dev_config, dialogue_content, tmp_path)
    meta = SayMeta(expression="happy", gesture="nod", start=time.perf_counter(), llm_ms=7)
    await run(s, s.ctl.voice.say(REPLY, meta, body=s.pet, split=True))
    assert [(text, expr) for text, _, expr in s.pet.spoken] == [
        (PARTS[0], "happy"),
        (PARTS[1], "happy"),
    ]
    assert all(audio is not None for _, audio, _ in s.pet.spoken)
    assert [c for c in s.pet.calls if c[0] in ("motion", "speak")] == [
        ("motion", "nod"),  # the gesture goes with the first part only
        ("speak", PARTS[0]),
        ("speak", PARTS[1]),
    ]
    (logged,) = pipi_turns(s)  # ONE turn for the whole reply, as before
    assert logged["text"] == REPLY and logged["parts"] == 2
    assert logged["tts_first_ms"] == logged["tts_ms"] and logged["total_ms"] is not None
    assert logged["llm_ms"] == 7 and logged["audio"] is True
    assert s.tts.texts == PARTS
    assert [t.text for t in s.pushed if getattr(t, "type", None) == "turn"] == [REPLY]
    assert s.ctl.state.history[-1].text == REPLY


async def test_next_sentence_is_synthesized_while_the_first_one_plays(
    dev_config: LoadedConfig, dialogue_content: DialogueContent, tmp_path: Path
) -> None:
    log: list[tuple[str, str]] = []
    pet = SlowSpeakBody(log, name="desktop_pet")
    s = session_with(
        dev_config,
        dialogue_content,
        tmp_path,
        LoggedTts(log=log),
        bodies={"desktop_pet": pet, "fake_robot": FakeBody(name="fake_robot")},
    )
    await run(s, s.ctl.voice.say(REPLY, SayMeta(), body=pet, split=True))
    assert log.index(("tts", PARTS[0])) < log.index(("speak_start", PARTS[0]))
    assert log.index(("tts", PARTS[1])) < log.index(("speak_end", PARTS[0]))
    assert log.index(("speak_end", PARTS[0])) < log.index(("speak_start", PARTS[1]))


async def test_parts_keep_their_order_when_a_later_one_is_faster(
    dev_config: LoadedConfig, dialogue_content: DialogueContent, tmp_path: Path
) -> None:
    text = "This first sentence is slow to make. The second one is quick. And the third too."
    tts = LoggedTts(slow={"This first sentence is slow to make.": 0.02})
    s = session_with(dev_config, dialogue_content, tmp_path, tts)
    await run(s, s.ctl.voice.say(text, SayMeta(), body=s.pet, split=True))
    assert [t for t, _, _ in s.pet.spoken] == [
        "This first sentence is slow to make.",
        "The second one is quick.",
        "And the third too.",
    ]


async def test_unsplit_and_fixed_lines_stay_one_speak(
    dev_config: LoadedConfig, dialogue_content: DialogueContent, tmp_path: Path
) -> None:
    s = make_session(dev_config, dialogue_content, tmp_path)
    await run(s, s.ctl.voice.say(REPLY, SayMeta(), body=s.pet))
    await run(
        s, s.ctl.voice.say(REPLY, SayMeta(line_id="x"), body=s.pet, split=True, cacheable=True)
    )
    assert [t for t, _, _ in s.pet.spoken] == [REPLY, REPLY]
    assert [d["parts"] for d in pipi_turns(s)] == [1, 1]


async def test_a_failed_later_part_is_shown_as_a_caption(
    dev_config: LoadedConfig, dialogue_content: DialogueContent, tmp_path: Path
) -> None:
    s = session_with(dev_config, dialogue_content, tmp_path, LoggedTts(fail={PARTS[1]}))
    await run(s, s.ctl.voice.say(REPLY, SayMeta(), body=s.pet, split=True))
    assert [(t, a is not None) for t, a, _ in s.pet.spoken] == [(PARTS[0], True), (PARTS[1], False)]
    (error,) = s.data("tts_error")
    assert error["fallback"] == "captions_only"
    assert pipi_turns(s)[0]["audio"] is True


async def test_cancelling_a_reply_also_stops_the_pending_synthesis(
    dev_config: LoadedConfig, dialogue_content: DialogueContent, tmp_path: Path
) -> None:
    log: list[tuple[str, str]] = []
    pet = SlowSpeakBody(log, name="desktop_pet")
    tts = LoggedTts(log=log, slow={PARTS[1]: 5.0})
    s = session_with(
        dev_config,
        dialogue_content,
        tmp_path,
        tts,
        bodies={"desktop_pet": pet, "fake_robot": FakeBody(name="fake_robot")},
    )
    task = asyncio.ensure_future(s.ctl.voice.say(REPLY, SayMeta(), body=pet, split=True))
    for _ in range(1000):
        if ("speak_end", PARTS[0]) in log:
            break
        await asyncio.sleep(0.005)
    s.ctl.voice.stop()  # emergency stop: the phase is cancelled too
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert tts.cancelled == [PARTS[1]]
    assert [t for t, _, _ in pet.spoken] == [PARTS[0]]


# --- thinking filler -------------------------------------------------------------------------


def test_fillers_come_from_lines_yaml_per_persona(dialogue_content: DialogueContent) -> None:
    for persona in ("cheerful", "calm", "witty"):
        options = dialogue_content.fillers(persona)
        assert options, persona
        assert all(0 < len(text.split()) <= 5 and "{" not in text for text in options)


async def test_slow_reply_gets_one_short_cached_filler(
    dev_config: LoadedConfig, dialogue_content: DialogueContent, tmp_path: Path
) -> None:
    # off in base.yaml since Nov 29 (it delayed replies): switched on here to test the feature
    s = happy(dev_config, dialogue_content, tmp_path, dialogue={"filler_after_ms": 600})
    s.chat.delay_s = 0.05  # real time; virtual time jumps past filler_after_ms meanwhile
    await s.run()
    fillers = s.data("filler")
    assert fillers
    options = set(dialogue_content.fillers("witty"))
    assert all(f["text"] in options and f["waited_ms"] >= 590 for f in fillers)
    turns = pipi_turns(s)
    filler_turns = [i for i, d in enumerate(turns) if d.get("line_id") == "filler"]
    assert len(filler_turns) == len(fillers)
    for i in filler_turns:  # each filler is followed by a real reply, never by another filler
        assert turns[i]["expression"] == "thinking"
        assert turns[i + 1].get("line_id") != "filler"
        assert "total_ms" not in turns[i]  # the reply's latency stays on the reply turn
    assert len({f["text"] for f in fillers[:2]}) == min(2, len(options))  # no repeat in a row


async def test_fast_reply_has_no_filler(
    dev_config: LoadedConfig, dialogue_content: DialogueContent, tmp_path: Path
) -> None:
    s = happy(dev_config, dialogue_content, tmp_path)
    await s.run()
    assert s.data("filler") == []


async def test_filler_can_be_switched_off(
    dev_config: LoadedConfig, dialogue_content: DialogueContent, tmp_path: Path
) -> None:
    s = happy(dev_config, dialogue_content, tmp_path, dialogue={"filler_after_ms": None})
    s.chat.delay_s = 0.05
    await s.run()
    assert s.data("filler") == []


async def test_llm_replies_are_split_into_sentences_in_a_session(
    dev_config: LoadedConfig, dialogue_content: DialogueContent, tmp_path: Path
) -> None:
    s = make_session(
        dev_config,
        dialogue_content,
        tmp_path,
        script=["calm", "I'm Lena"],
        llm=[turn(REPLY, memory_updates={"name": "Lena"})],
    )
    await s.run()
    spoken = [t for t, _, _ in s.pet.spoken]
    assert spoken[spoken.index(PARTS[0]) + 1] == PARTS[1]
    (reply,) = [d for d in pipi_turns(s) if d["parts"] == 2]
    assert reply["text"] == "Nice to meet you, [NAME]! What do you do for fun?"  # name redacted


async def test_fillers_are_prewarmed_into_the_tts_cache(
    dev_config: LoadedConfig, dialogue_content: DialogueContent, tmp_path: Path
) -> None:
    s = make_session(
        dev_config, dialogue_content, tmp_path, tts_cache_dir=tmp_path / "tts", script=["calm"]
    )
    await s.run()
    assert set(dialogue_content.fillers("calm")) <= set(s.tts.texts)
