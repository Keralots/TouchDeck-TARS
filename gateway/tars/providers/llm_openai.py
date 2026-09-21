"""Streaming chat completion against any OpenAI-compatible endpoint.

Default target is Gemini's compatibility endpoint, which has a free tier
generous enough for a household robot. Ollama and OpenAI work unchanged.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator
from typing import Any

import aiohttp

from .base import (
    LLMProvider,
    Message,
    ProviderUnavailable,
    ToolCall,
    parse_tool_calls,
)

log = logging.getLogger(__name__)


class _Overloaded(Exception):
    """A transient 429/503 from the provider, worth one more try."""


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
        retries: int = 2,
        retry_delay: float = 0.5,
    ) -> None:
        self._url = base_url.rstrip("/") + "/chat/completions"
        self._model = model
        self._api_key = api_key
        self._temperature = temperature
        self._max_tokens = max_tokens
        # Vendor-specific knobs, e.g. reasoning_effort to stop newer Gemini
        # flash models thinking before every line of dialogue.
        self._extra_params = dict(extra_params or {})
        self._retries = retries
        self._retry_delay = retry_delay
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

    async def complete(
        self, messages: list[Message], tools: list[dict[str, Any]] | None = None
    ) -> AsyncIterator[str | ToolCall]:
        body = {
            "model": self._model,
            "messages": messages,
            "temperature": self._temperature,
            "max_tokens": self._max_tokens,
            "stream": True,
            **self._extra_params,
        }
        if tools:
            body["tools"] = tools
            body["tool_choice"] = "auto"
        # Free tiers return 429/503 under load. Retrying is only safe before the
        # first token, since after that the caller has already spoken part of
        # the reply and a second attempt would repeat it.
        for attempt in range(self._retries + 1):
            try:
                async for delta in self._attempt(body):
                    yield delta
                return
            except _Overloaded as exc:
                if attempt == self._retries:
                    raise ProviderUnavailable(str(exc)) from exc
                delay = self._retry_delay * (2**attempt)
                log.warning("LLM overloaded (%s); retrying in %.1fs", exc, delay)
                await asyncio.sleep(delay)

    async def _attempt(self, body: dict[str, Any]) -> AsyncIterator[str | ToolCall]:
        started = False
        # Tool calls stream in fragments keyed by index: the name arrives once,
        # the arguments JSON a few characters at a time. Accumulate and emit
        # them after the text, when they are whole.
        fragments: dict[int, dict[str, Any]] = {}
        try:
            session = await self._http()
            async with session.post(self._url, json=body) as response:
                if response.status in (429, 503):
                    detail = await response.text()
                    raise _Overloaded(f"{response.status}: {detail[:160]}")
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
                        break
                    try:
                        chunk = json.loads(data)
                    except json.JSONDecodeError:
                        log.debug("skipping unparsable SSE chunk: %r", data[:120])
                        continue
                    choices = chunk.get("choices") or []
                    if not choices:
                        continue
                    delta = choices[0].get("delta") or {}
                    content = delta.get("content")
                    if content:
                        started = True
                        yield content
                    for call in delta.get("tool_calls") or []:
                        started = True
                        slot = fragments.setdefault(
                            int(call.get("index", 0)), {"arguments": ""}
                        )
                        if call.get("id"):
                            slot["id"] = call["id"]
                        function = call.get("function") or {}
                        if function.get("name"):
                            slot["name"] = function["name"]
                        if function.get("arguments"):
                            slot["arguments"] += function["arguments"]
        except aiohttp.ClientError as exc:
            if started:
                raise ProviderUnavailable(f"LLM stream broke: {exc}") from exc
            raise _Overloaded(f"transport failure: {exc}") from exc

        for call in parse_tool_calls(fragments):
            yield call

    async def aclose(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()
