"""Gemini native adapter (endpoint :generateContent / streamGenerateContent).

Mặc định Gemini đã chạy qua adapter OpenAI-compat, nhưng giữ bản native này cho
trường hợp cần systemInstruction / safetySettings riêng, hoặc endpoint compat đổi.
"""
from __future__ import annotations

import json
import time
from typing import Any

import httpx

from ..types import ProviderError, Usage
from .base import BaseProvider, TokenCallback


class GeminiProvider(BaseProvider):
    kind = "gemini"

    def _url(self) -> str:
        m = self.cfg.model
        if not m.startswith("models/"):
            m = "models/" + m
        base = self.cfg.base_url.rstrip("/")
        if "/v1beta" not in base:
            base += "/v1beta"
        return f"{base}/{m}:streamGenerateContent?alt=sse&key={self.cfg.api_key}"

    def _convert(self, messages: list[dict[str, Any]]) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
        system: str | None = None
        contents: list[dict[str, Any]] = []
        for m in messages:
            role, text = m.get("role"), m.get("content", "")
            if role == "system":
                system = (system + "\n" + text) if system else text
            elif role == "assistant":
                contents.append({"role": "model", "parts": [{"text": text}]})
            else:
                contents.append({"role": "user", "parts": [{"text": text}]})
        si = {"parts": [{"text": system}]} if system else None
        return si, contents

    async def chat(
        self,
        messages: list[dict[str, Any]],
        *,
        temperature: float = 0.6,
        max_tokens: int = 2048,
        on_token: TokenCallback | None = None,
    ) -> tuple[str, Usage, float | None]:
        system_instruction, contents = self._convert(messages)
        payload: dict[str, Any] = {
            "contents": contents,
            "generationConfig": {"temperature": temperature, "maxOutputTokens": max_tokens},
        }
        if system_instruction:
            payload["systemInstruction"] = system_instruction

        t0 = time.perf_counter()
        parts: list[str] = []
        ttft: float | None = None
        usage = Usage()

        try:
            async with self._client().stream(
                "POST", self._url(), headers={"Content-Type": "application/json"}, json=payload
            ) as resp:
                if resp.status_code >= 400:
                    body = (await resp.aread()).decode("utf-8", "replace")
                    self._raise_for_status(resp, body)
                buf = ""
                async for raw in resp.aiter_bytes():
                    buf += raw.decode("utf-8", "replace")
                    while "\n" in buf:
                        line, buf = buf.split("\n", 1)
                        line = line.strip()
                        if not line.startswith("data:"):
                            continue
                        payload_str = line[5:].strip()
                        if not payload_str:
                            continue
                        try:
                            obj = json.loads(payload_str)
                        except json.JSONDecodeError:
                            continue
                        um = obj.get("usageMetadata") or {}
                        if um:
                            usage.tokens_in = int(um.get("promptTokenCount") or usage.tokens_in)
                            usage.tokens_out = int(
                                um.get("candidatesTokenCount") or usage.tokens_out
                            )
                        for cand in obj.get("candidates", []):
                            for p in (cand.get("content") or {}).get("parts", []):
                                chunk = p.get("text")
                                if chunk:
                                    if ttft is None:
                                        ttft = (time.perf_counter() - t0) * 1000
                                    parts.append(chunk)
                                    if on_token:
                                        r = on_token(chunk)
                                        if hasattr(r, "__await__"):
                                            await r
        except httpx.TimeoutException as exc:
            raise ProviderError(self.name, f"timeout: {exc}", retryable=True) from exc
        except httpx.HTTPError as exc:
            raise ProviderError(self.name, f"lỗi mạng: {exc}", retryable=True) from exc

        if not parts:
            raise ProviderError(self.name, "stream rỗng", retryable=True)
        return "".join(parts), usage, ttft
