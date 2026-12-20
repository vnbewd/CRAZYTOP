"""Adapter cho mọi API tương thích OpenAI: Groq, Cerebras, Mistral, DeepSeek,
OpenRouter, Together, Google (endpoint /openai), Ollama (/v1)...

Một code, sáu nhà. Thêm nhà mới = thêm một dòng trong config.py.
"""
from __future__ import annotations

import json
import time
from typing import Any

import httpx

from ..types import ProviderError, Usage
from .base import BaseProvider, TokenCallback, sse_json_lines


class OpenAICompatProvider(BaseProvider):
    kind = "openai"

    async def chat(
        self,
        messages: list[dict[str, Any]],
        *,
        temperature: float = 0.6,
        max_tokens: int = 2048,
        on_token: TokenCallback | None = None,
    ) -> tuple[str, Usage, float | None]:
        url = self.cfg.base_url.rstrip("/") + "/chat/completions"
        payload = {
            "model": self.cfg.model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": True,
            # nhiều nhà trả usage trong stream khi bật cờ này (OpenAI, Groq, DeepSeek)
            "stream_options": {"include_usage": True},
        }

        t0 = time.perf_counter()
        parts: list[str] = []
        ttft: float | None = None
        usage = Usage()

        try:
            async with self._client().stream(
                "POST", url, headers=self._headers(), json=payload
            ) as resp:
                if resp.status_code >= 400:
                    body = (await resp.aread()).decode("utf-8", "replace")
                    # một số nhà không nhận stream_options -> thử lại không kèm cờ
                    if resp.status_code in (400, 422) and "stream_options" in body:
                        return await self._chat_no_usage(messages, temperature, max_tokens, on_token)
                    self._raise_for_status(resp, body)

                buf = ""
                async for raw in resp.aiter_bytes():
                    buf += raw.decode("utf-8", "replace")
                    while "\n" in buf:
                        line, buf = buf.split("\n", 1)
                        line = line.strip()
                        if not line:
                            continue
                        obj = sse_json_lines(line)
                        if obj is None:
                            continue
                        if obj.get("usage"):
                            usage.tokens_in = int(obj["usage"].get("prompt_tokens") or usage.tokens_in)
                            usage.tokens_out = int(
                                obj["usage"].get("completion_tokens") or usage.tokens_out
                            )
                        for choice in obj.get("choices", []):
                            delta = choice.get("delta") or {}
                            chunk = delta.get("content")
                            if chunk:
                                if ttft is None:
                                    ttft = (time.perf_counter() - t0) * 1000
                                parts.append(chunk)
                                if on_token:
                                    await _maybe_await(on_token(chunk))
                if not parts:
                    # provider trả JSON thường (không stream) dù đã xin stream
                    obj = json.loads(buf) if buf.strip().startswith("{") else None
                    if obj:
                        return self._from_non_stream(obj, t0)
                    raise ProviderError(self.name, "stream rỗng", retryable=True)
        except httpx.TimeoutException as exc:
            raise ProviderError(self.name, f"timeout: {exc}", retryable=True) from exc
        except httpx.HTTPError as exc:
            raise ProviderError(self.name, f"lỗi mạng: {exc}", retryable=True) from exc

        return "".join(parts), usage, ttft

    async def _chat_no_usage(
        self, messages: list[dict[str, Any]], temperature: float, max_tokens: int, on_token
    ) -> tuple[str, Usage, float | None]:
        url = self.cfg.base_url.rstrip("/") + "/chat/completions"
        payload = {
            "model": self.cfg.model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": True,
        }
        t0 = time.perf_counter()
        parts: list[str] = []
        ttft: float | None = None
        async with self._client().stream("POST", url, headers=self._headers(), json=payload) as resp:
            if resp.status_code >= 400:
                body = (await resp.aread()).decode("utf-8", "replace")
                self._raise_for_status(resp, body)
            buf = ""
            async for raw in resp.aiter_bytes():
                buf += raw.decode("utf-8", "replace")
                while "\n" in buf:
                    line, buf = buf.split("\n", 1)
                    obj = sse_json_lines(line.strip())
                    if not obj:
                        continue
                    for choice in obj.get("choices", []):
                        chunk = (choice.get("delta") or {}).get("content")
                        if chunk:
                            if ttft is None:
                                ttft = (time.perf_counter() - t0) * 1000
                            parts.append(chunk)
                            if on_token:
                                await _maybe_await(on_token(chunk))
        return "".join(parts), Usage(), ttft

    def _from_non_stream(self, obj: dict[str, Any], t0: float) -> tuple[str, Usage, float]:
        text = ""
        for choice in obj.get("choices", []):
            text += (choice.get("message") or {}).get("content") or ""
        usage = Usage()
        if obj.get("usage"):
            usage.tokens_in = int(obj["usage"].get("prompt_tokens") or 0)
            usage.tokens_out = int(obj["usage"].get("completion_tokens") or 0)
        return text, usage, (time.perf_counter() - t0) * 1000


async def _maybe_await(value: Any) -> None:
    if hasattr(value, "__await__"):
        await value
