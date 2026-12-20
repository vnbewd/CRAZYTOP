"""Ollama local (Qwen trên PC của bạn) — đường cuối, 0 đồng, không bao giờ bị ban."""
from __future__ import annotations

import json
import time
from typing import Any

import httpx

from ..types import ProviderError, Usage
from .base import BaseProvider, TokenCallback


class OllamaProvider(BaseProvider):
    kind = "ollama"

    async def chat(
        self,
        messages: list[dict[str, Any]],
        *,
        temperature: float = 0.6,
        max_tokens: int = 2048,
        on_token: TokenCallback | None = None,
    ) -> tuple[str, Usage, float | None]:
        url = self.cfg.base_url.rstrip("/") + "/api/chat"
        payload = {
            "model": self.cfg.model,
            "messages": messages,
            "stream": True,
            "keep_alive": "30m",  # giữ model trong RAM để câu sau không phải load lại
            "options": {"temperature": temperature, "num_predict": max_tokens},
        }
        t0 = time.perf_counter()
        parts: list[str] = []
        ttft: float | None = None
        usage = Usage()

        try:
            async with self._client().stream(
                "POST", url, headers={"Content-Type": "application/json"}, json=payload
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
                        if not line:
                            continue
                        try:
                            obj = json.loads(line)
                        except json.JSONDecodeError:
                            continue
                        chunk = (obj.get("message") or {}).get("content")
                        if chunk:
                            if ttft is None:
                                ttft = (time.perf_counter() - t0) * 1000
                            parts.append(chunk)
                            if on_token:
                                r = on_token(chunk)
                                if hasattr(r, "__await__"):
                                    await r
                        if obj.get("done") and obj.get("prompt_eval_count") is not None:
                            usage.tokens_in = int(obj.get("prompt_eval_count") or 0)
                            usage.tokens_out = int(obj.get("eval_count") or 0)
        except httpx.HTTPError as exc:
            raise ProviderError(self.name, f"không kết nối được Ollama: {exc}", retryable=False) from exc

        if not parts:
            raise ProviderError(self.name, "Ollama trả rỗng (model chưa pull?)", retryable=False)
        return "".join(parts), usage, ttft
