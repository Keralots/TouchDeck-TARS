"""ASR against any OpenAI-compatible /audio/transcriptions endpoint.

Verified targets: OpenAI, speaches, faster-whisper-server, whisper.cpp server.
Running one of those locally keeps audio off the internet and costs nothing.
"""

from __future__ import annotations

import logging

import aiohttp

from ..audio import pcm_to_wav
from .base import ASRProvider, ProviderUnavailable, Transcript

log = logging.getLogger(__name__)


class OpenAICompatibleASR(ASRProvider):
    def __init__(
        self,
        base_url: str,
        model: str,
        api_key: str | None = None,
        language: str | None = None,
        timeout: float = 30.0,
        prompt: str | None = None,
    ) -> None:
        self._url = base_url.rstrip("/") + "/audio/transcriptions"
        self._model = model
        self._api_key = api_key
        self._language = language
        # Whisper biases decoding toward the vocabulary and phrasing in this
        # string. It earns its keep on short imperatives, which arrive with no
        # context: "Zgas lampke" came back as "Zdac lampke" without it.
        #
        # It cuts both ways, and dangerously here. Whisper already invents
        # plausible words for near-silence, and a prompt full of commands
        # makes the invented words *commands* -- a phantom "zapal lampke" that
        # actually switches a lamp. The voiced-frame threshold in session.py is
        # what stands between that and the relay, so leave this unset unless
        # misheard commands are a measured problem.
        self._prompt = prompt
        self._timeout = aiohttp.ClientTimeout(total=timeout)
        self._session: aiohttp.ClientSession | None = None

    async def _http(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            headers = {}
            if self._api_key:
                headers["Authorization"] = f"Bearer {self._api_key}"
            self._session = aiohttp.ClientSession(
                headers=headers, timeout=self._timeout
            )
        return self._session

    async def transcribe(self, pcm: bytes, sample_rate: int) -> Transcript:
        if not pcm:
            return Transcript("")
        form = aiohttp.FormData()
        form.add_field(
            "file",
            pcm_to_wav(pcm, sample_rate),
            filename="utterance.wav",
            content_type="audio/wav",
        )
        form.add_field("model", self._model)
        # verbose_json also reports the detected language, which decides which
        # voice answers. Pinning `language` disables detection, so only send it
        # when the caller explicitly wants one language.
        form.add_field("response_format", "verbose_json")
        if self._language:
            form.add_field("language", self._language)
        if self._prompt:
            form.add_field("prompt", self._prompt)

        try:
            session = await self._http()
            async with session.post(self._url, data=form) as response:
                if response.status != 200:
                    body = await response.text()
                    raise ProviderUnavailable(
                        f"ASR {response.status}: {body[:300]}"
                    )
                payload = await response.json()
        except aiohttp.ClientError as exc:
            raise ProviderUnavailable(f"ASR transport failure: {exc}") from exc

        return Transcript(
            text=(payload.get("text") or "").strip(),
            language=payload.get("language") or self._language,
        )

    async def aclose(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()
