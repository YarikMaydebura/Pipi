"""Webcam snapshots for Reverse Crocodile ("you act, I guess", docs/GAMES.md §3.5).

``SnapshotCamera`` is what the game knows: ``snapshot()`` returns ONE downscaled JPEG of the
newest webcam frame as bytes, ``close()`` releases the camera. The real one
(``WebcamSnapshotCamera``) reuses the capture thread of ``vision/webcam.py``; the test fake is
``fakes.FakeSnapshotCamera``.

Privacy (CLAUDE.md): the JPEG exists in memory only. Nothing here writes it to disk or logs
it; the game sends it to gpt-5-nano (the only place it ever goes) and then drops it.
"""

from __future__ import annotations

import asyncio
from typing import Any, Protocol

from pipi_brain.resilience import describe_error
from pipi_brain.vision.webcam import CameraError, FrameSource, OpenCvFrameSource, WebcamCapture


class SnapshotError(Exception):
    """No snapshot: the camera cannot be opened, stalled or the image could not be encoded."""


class SnapshotCamera(Protocol):
    async def snapshot(self) -> bytes:
        """One JPEG of the newest frame (opens the camera if needed). Raises SnapshotError."""
        ...

    async def close(self) -> None:
        """Release the camera (safe to call twice)."""
        ...


def encode_jpeg(image: Any, *, long_side: int, quality: int) -> bytes:
    """RGB array (height, width, 3) -> JPEG bytes, downscaled so the long side <= ``long_side``.

    Uses OpenCV (the ``[vision]`` extra). Raises SnapshotError.
    """
    try:
        import cv2  # optional dependency
    except ImportError as exc:
        raise SnapshotError('opencv not installed (pip install -e ".[vision]")') from exc
    height, width = image.shape[:2]
    scale = long_side / max(height, width)
    if scale < 1:
        size = (max(1, round(width * scale)), max(1, round(height * scale)))
        image = cv2.resize(image, size, interpolation=cv2.INTER_AREA)
    bgr = cv2.cvtColor(image, cv2.COLOR_RGB2BGR)
    ok, buffer = cv2.imencode(".jpg", bgr, [cv2.IMWRITE_JPEG_QUALITY, quality])
    if not ok:
        raise SnapshotError("the frame could not be encoded as JPEG")
    return bytes(buffer)


class WebcamSnapshotCamera:
    """``SnapshotCamera`` on the laptop webcam. Creating it does not open the camera."""

    def __init__(
        self,
        *,
        long_side: int,
        quality: int,
        source: FrameSource | None = None,
        camera_index: int = 0,
        open_timeout_s: float = 5.0,
        frame_timeout_s: float = 2.0,
    ) -> None:
        self._long_side = long_side
        self._quality = quality
        self._open_timeout_s = open_timeout_s
        self._frame_timeout_s = frame_timeout_s
        self._capture = WebcamCapture(source or OpenCvFrameSource(camera_index))
        self._last_index = 0

    async def snapshot(self) -> bytes:
        try:
            if not self._capture.running:
                await self._capture.start(
                    open_timeout_s=self._open_timeout_s,
                    first_frame_timeout_s=self._frame_timeout_s,
                )
            frame = await self._capture.next_frame(
                after_index=self._last_index, timeout_s=self._frame_timeout_s
            )
        except CameraError as exc:
            raise SnapshotError(f"camera: {exc}") from exc
        self._last_index = frame.index
        try:
            return await asyncio.to_thread(
                encode_jpeg, frame.image, long_side=self._long_side, quality=self._quality
            )
        except SnapshotError:
            raise
        except Exception as exc:  # a broken frame from the driver
            raise SnapshotError(f"encoding failed: {describe_error(exc)}") from exc

    async def close(self) -> None:
        self._last_index = 0
        await self._capture.close()
