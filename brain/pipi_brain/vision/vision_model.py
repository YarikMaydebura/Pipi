"""gpt-5-nano with image input, for Reverse Crocodile (docs/GAMES.md §3.5).

``VisionModel`` is the interface (real: ``OpenAIVisionModel``, fake:
``fakes.FakeVisionModel``): one system prompt, one short text and ONE JPEG in, the raw JSON
text out. Timeouts, retries and fallbacks are the caller's job (the game). The model name
comes from config (``models.dialogue``: gpt-5-nano is the only model allowed for vision).

Privacy: the image is put into the request as a base64 data URL and nowhere else; it is never
logged. Errors are reported without the request (``resilience.describe_error``).
"""

from __future__ import annotations

import base64
from typing import TYPE_CHECKING, Any, Literal, Protocol

from pipi_brain.config import ReasoningEffort
from pipi_brain.dialogue.llm import LlmError

if TYPE_CHECKING:
    from openai import AsyncOpenAI

ImageDetail = Literal["low", "high", "auto"]


class VisionModel(Protocol):
    async def complete_json(self, system: str, text: str, image_jpeg: bytes) -> str:
        """The raw text of the model's JSON answer about the image. Raises on failure."""
        ...


def image_messages(
    system: str, text: str, image_jpeg: bytes, *, detail: ImageDetail
) -> list[dict[str, Any]]:
    """Chat Completions messages: the system prompt, then the text and the image (data URL)."""
    url = "data:image/jpeg;base64," + base64.b64encode(image_jpeg).decode("ascii")
    return [
        {"role": "system", "content": system},
        {
            "role": "user",
            "content": [
                {"type": "text", "text": text},
                {"type": "image_url", "image_url": {"url": url, "detail": detail}},
            ],
        },
    ]


class OpenAIVisionModel:
    """gpt-5-nano via Chat Completions in JSON mode, with one image (no ``temperature``)."""

    def __init__(
        self,
        client: AsyncOpenAI,
        *,
        model: str,
        reasoning_effort: ReasoningEffort,
        max_output_tokens: int,
        detail: ImageDetail = "low",
    ) -> None:
        self._client = client
        self._model = model
        self._reasoning_effort = reasoning_effort
        self._max_output_tokens = max_output_tokens
        self._detail = detail

    async def complete_json(self, system: str, text: str, image_jpeg: bytes) -> str:
        response = await self._client.chat.completions.create(
            model=self._model,
            messages=image_messages(system, text, image_jpeg, detail=self._detail),  # type: ignore[arg-type]
            reasoning_effort=self._reasoning_effort,
            response_format={"type": "json_object"},
            max_completion_tokens=self._max_output_tokens,
        )
        if not response.choices:
            raise LlmError("response has no choices")
        choice = response.choices[0]
        content = choice.message.content
        if not content:
            raise LlmError(f"empty answer (finish_reason={choice.finish_reason})")
        return content
