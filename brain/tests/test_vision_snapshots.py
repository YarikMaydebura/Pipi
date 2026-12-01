"""Reverse Crocodile's vision parts: webcam JPEG snapshots and gpt-5-nano with an image.

No real webcam and no network: a scripted frame source and a fake OpenAI client.
"""

from __future__ import annotations

import base64
import threading
import time
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest

from pipi_brain.dialogue.llm import LlmError
from pipi_brain.vision.snapshots import SnapshotError, WebcamSnapshotCamera, encode_jpeg
from pipi_brain.vision.vision_model import OpenAIVisionModel, image_messages
from pipi_brain.vision.webcam import CameraError


@pytest.fixture
def cv2() -> Any:
    """OpenCV (the [vision] extra; CI installs only [dev]: these tests are skipped there)."""
    return pytest.importorskip("cv2")


class ImageSource:
    """A ``FrameSource`` that delivers a grey 640x480 RGB image at ~100 fps."""

    def __init__(self, open_error: Exception | None = None) -> None:
        self._open_error = open_error
        self.released = 0
        self.reads = 0
        self._lock = threading.Lock()

    def open(self) -> None:
        if self._open_error is not None:
            raise self._open_error

    def read(self) -> Any | None:
        time.sleep(0.01)
        with self._lock:
            self.reads += 1
        return np.full((480, 640, 3), 128, dtype=np.uint8)

    def release(self) -> None:
        self.released += 1


def test_encode_jpeg_downscales_to_the_long_side(cv2: Any) -> None:
    image = np.zeros((480, 640, 3), dtype=np.uint8)
    image[:, :320] = (255, 0, 0)  # red left half (RGB)

    jpeg = encode_jpeg(image, long_side=512, quality=70)

    assert jpeg[:2] == b"\xff\xd8"  # a JPEG
    decoded = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
    assert decoded.shape[:2] == (384, 512)
    blue, green, red = decoded[100, 50]
    assert red > 200 and blue < 60  # colours kept (RGB in, BGR for OpenCV)


def test_encode_jpeg_never_upscales(cv2: Any) -> None:
    jpeg = encode_jpeg(np.zeros((100, 200, 3), dtype=np.uint8), long_side=512, quality=70)
    decoded = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
    assert decoded.shape[:2] == (100, 200)


async def test_webcam_snapshot_camera_opens_on_demand_and_releases(cv2: Any) -> None:
    source = ImageSource()
    camera = WebcamSnapshotCamera(long_side=256, quality=60, source=source)
    try:
        first = await camera.snapshot()
        second = await camera.snapshot()
    finally:
        await camera.close()
        await camera.close()  # safe twice
    for jpeg in (first, second):
        decoded = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
        assert decoded.shape[:2] == (192, 256)
    assert source.released >= 1
    assert not any(t.name == "webcam-capture" and t.is_alive() for t in threading.enumerate())


async def test_a_camera_that_cannot_open_is_a_snapshot_error() -> None:
    camera = WebcamSnapshotCamera(
        long_side=256, quality=60, source=ImageSource(open_error=CameraError("no camera 0"))
    )
    with pytest.raises(SnapshotError, match="no camera 0"):
        await camera.snapshot()
    await camera.close()


# --- gpt-5-nano with an image ---------------------------------------------------------------------


class _FakeCompletions:
    def __init__(self, content: str | None) -> None:
        self.kwargs: dict[str, Any] = {}
        self._content = content

    async def create(self, **kwargs: Any) -> Any:
        self.kwargs = kwargs
        message = SimpleNamespace(content=self._content)
        return SimpleNamespace(choices=[SimpleNamespace(message=message, finish_reason="stop")])


def _model(content: str | None) -> tuple[OpenAIVisionModel, _FakeCompletions]:
    completions = _FakeCompletions(content)
    client: Any = SimpleNamespace(chat=SimpleNamespace(completions=completions))
    model = OpenAIVisionModel(
        client, model="gpt-5-nano", reasoning_effort="minimal", max_output_tokens=400
    )
    return model, completions


def test_image_messages_put_the_jpeg_into_a_data_url() -> None:
    messages = image_messages("SYSTEM", "what is it?", b"\xff\xd8JPEG", detail="low")
    assert messages[0] == {"role": "system", "content": "SYSTEM"}
    text, image = messages[1]["content"]
    assert text == {"type": "text", "text": "what is it?"}
    url = image["image_url"]["url"]
    assert url.startswith("data:image/jpeg;base64,")
    assert base64.b64decode(url.split(",", 1)[1]) == b"\xff\xd8JPEG"
    assert image["image_url"]["detail"] == "low"


async def test_openai_vision_model_sends_gpt5_nano_json_mode_and_the_image() -> None:
    model, completions = _model('{"guess": "a cat", "confidence": 0.7}')

    answer = await model.complete_json("SYSTEM", "Snapshot 1", b"JPEG")

    assert answer == '{"guess": "a cat", "confidence": 0.7}'
    sent = completions.kwargs
    assert sent["model"] == "gpt-5-nano"
    assert sent["reasoning_effort"] == "minimal"
    assert sent["response_format"] == {"type": "json_object"}
    assert sent["max_completion_tokens"] == 400
    assert "temperature" not in sent
    assert sent["messages"][1]["content"][1]["type"] == "image_url"


async def test_openai_vision_model_rejects_an_empty_answer() -> None:
    model, _ = _model(None)
    with pytest.raises(LlmError, match="empty answer"):
        await model.complete_json("SYSTEM", "Snapshot 1", b"JPEG")
