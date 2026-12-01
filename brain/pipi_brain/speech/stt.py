"""Speech-to-text with gpt-4o-mini-transcribe (model name comes from config.models.stt).

``language`` (``models.stt_language``, ISO-639-1 such as ``en``) tells the model what language
to expect; without it, a short or accented utterance can come back in another language or
script (a live test turned Russian into Chinese characters). None = let the model guess.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from openai import AsyncOpenAI


class OpenAISpeechToText:
    def __init__(self, client: AsyncOpenAI, *, model: str, language: str | None = "en") -> None:
        self._client = client
        self._model = model
        self._language = language

    async def transcribe(self, wav: bytes) -> str:
        language = {"language": self._language} if self._language else {}
        result = await self._client.audio.transcriptions.create(
            model=self._model,
            file=("utterance.wav", wav, "audio/wav"),
            response_format="json",
            **language,
        )
        return result.text.strip()
