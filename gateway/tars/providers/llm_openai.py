"""Streaming chat completion against any OpenAI-compatible endpoint.

Default target is Gemini's compatibility endpoint, which has a free tier
generous enough for a household robot. Ollama and OpenAI work unchanged.
"""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator

import aiohttp

from .base import LLMProvider, Message, ProviderUnavailable

log = logging.getLogger(__name__)


class OpenAICompatibleLLM(LLMProvider):
    def __init__(
        self,
        base_url: str,
        model: str,
        api_key: str | None = None,
        temperature: float = 0.8,
        max_tokens: int = 400,
        timeout: float = 60.0,
        extra_params: dict[str, Any] | None = None,
    ) -> None:
        self._url = base_url.rstrip("/") + "/chat/completions"
        self._model = model
        self._api_key = api_key
        self._temperature = temperature
        self._max_tokens = max_tokens
        # Vendor-specific knobs, e.g. reasoning_effort to stop newer Gemini
        # flash models thinking before every line of dialogue.
        self._extra_params = dict(extra_params or {})
        self._timeout = aiohttp.ClientTimeout(total=timeout, sock_read=30)
        self._session: aiohttp.ClientSession | None = None

    async def _http(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            headers = {"Content-Type": "application/json"}
            if self._api_key:
                headers["Authorization"] = f"Bearer {self._api_key}"
            self._session = aiohttp.ClientSession(
                headers=headers, timeout=self._timeout
            )
        return self._session

    async def complete(self, messages: list[Message]) -> AsyncIterator[str]:
        body = {
            "model": self._model,
            "messages": messages,
            "temperature": self._temperature,
            "max_tokens": self._max_tokens,
            "stream": True,
            **self._extra_params,
        }
        try:
            session = await self._http()
            async with session.post(self._url, json=body) as response:
                if response.status != 200:
                    detail = await response.text()
                    raise ProviderUnavailable(
                        f"LLM {response.status}: {detail[:300]}"
                    )
                async for raw in response.content:
                    line = raw.decode("utf-8", "replace").strip()
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        return
                    try:
                        chunk = json.loads(data)
                    except json.JSONDecodeError:
                        log.debug("skipping unparsable SSE chunk: %r", data[:120])
                        continue
                    choices = chunk.get("choices") or []
                    if not choices:
                        continue
                    delta = (choices[0].get("delta") or {}).get("content")
                    if delta:
                        yield delta
        except aiohttp.ClientError as exc:
            raise ProviderUnavailable(f"LLM transport failure: {exc}") from exc

    async def aclose(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()
