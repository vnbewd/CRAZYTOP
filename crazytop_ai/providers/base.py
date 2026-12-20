"""Lớp nền cho provider: giữ kết nối HTTP ấm, đo TTFT, chuẩn hoá lỗi."""
from __future__ import annotations

import asyncio
import json
import time
from typing import Any, Awaitable, Callable

import httpx

from ..config import ProviderConfig
from ..types import ProviderError, Usage

TokenCallback = Callable[[str], Awaitable[None] | None]

# Một client dùng chung cho tất cả request: giữ TCP + TLS ấm.
# Đây là tối ưu rẻ nhất và lớn nhất: bỏ 2-5s mở kết nối mỗi lần gọi.
_LIMITS = httpx.Limits(max_connections=32, max_keepalive_connections=16, keepalive_expiry=120.0)


class ClientPool:
    _clients: dict[str, httpx.AsyncClient] = {}

    @classmethod
    def get(cls, timeout: float) -> httpx.AsyncClient:
        key = f"default-{int(timeout)}"
        client = cls._clients.get(key)
        if client is None or client.is_closed:
            client = httpx.AsyncClient(
                limits=_LIMITS,
                timeout=httpx.Timeout(timeout, connect=10.0),
                follow_redirects=True,
                headers={"User-Agent": "CrazyTop-AI-Router/1.0"},
            )
            cls._clients[key] = client
        return client

    @classmethod
    async def aclose_all(cls) -> None:
        for c in list(cls._clients.values()):
            try:
                await c.aclose()
            except Exception:
                pass
        cls._clients.clear()


class BaseProvider:
    kind = "base"

    def __init__(self, cfg: ProviderConfig) -> None:
        self.cfg = cfg

    @property
    def name(self) -> str:
        return self.cfg.name

    def _headers(self) -> dict[str, str]:
        h = {"Content-Type": "application/json", "Accept": "text/event-stream"}
        if self.cfg.api_key:
            h["Authorization"] = f"Bearer {self.cfg.api_key}"
        h.update(self.cfg.extra_headers)
        return h

    def _client(self) -> httpx.AsyncClient:
        return ClientPool.get(self.cfg.timeout)

    @staticmethod
    def _parse_retry_after(resp: httpx.Response) -> float | None:
        for key in ("retry-after", "x-ratelimit-reset-requests", "x-ratelimit-reset-tokens"):
            raw = resp.headers.get(key)
            if not raw:
                continue
            try:
                return float(raw)
            except ValueError:
                # dạng "1m2.5s" hoặc "12s"
                total = 0.0
                num = ""
                for ch in raw:
                    if ch.isdigit() or ch == ".":
                        num += ch
                    elif ch in "smh" and num:
                        mult = {"s": 1, "m": 60, "h": 3600}[ch]
                        total += float(num) * mult
                        num = ""
                if total:
                    return total
        return None

    def _raise_for_status(self, resp: httpx.Response, body: str) -> None:
        status = resp.status_code
        if status < 400:
            return
        retry_after = self._parse_retry_after(resp)
        snippet = body.strip().replace("\n", " ")[:300]
        if status == 429:
            raise ProviderError(
                self.name,
                f"429 hết quota/rate limit: {snippet}",
                status=status,
                retryable=False,
                retry_after=retry_after,
                quota=True,
            )
        if status in (401, 403):
            raise ProviderError(
                self.name, f"{status} sai key hoặc không có quyền: {snippet}", status=status
            )
        if status in (400, 404, 422):
            raise ProviderError(self.name, f"{status} request không hợp lệ: {snippet}", status=status)
        if status >= 500 or status in (408, 409):
            raise ProviderError(
                self.name, f"{status} lỗi phía server: {snippet}", status=status, retryable=True
            )
        raise ProviderError(self.name, f"{status}: {snippet}", status=status)

    async def chat(
        self,
        messages: list[dict[str, Any]],
        *,
        temperature: float = 0.6,
        max_tokens: int = 2048,
        on_token: TokenCallback | None = None,
    ) -> tuple[str, Usage, float | None]:
        """Trả về (text, usage, ttft_ms). Lớp con phải cài đặt."""
        raise NotImplementedError

    # tiện ích cho lớp con: đo TTFT + gọi callback
    async def _emit(
        self, chunk: str, parts: list[str], on_token: TokenCallback | None, t0: float
    ) -> tuple[float | None, list[str]]:
        ttft: float | None = None
        if chunk:
            if not parts:
                ttft = (time.perf_counter() - t0) * 1000
            parts.append(chunk)
            if on_token:
                r = on_token(chunk)
                if asyncio.iscoroutine(r):
                    await r
        return ttft, parts


def sse_json_lines(line: str) -> dict[str, Any] | None:
    """Bóc một dòng 'data: {...}' thành dict. Trả None nếu không phải JSON."""
    if not line.startswith("data:"):
        return None
    payload = line[5:].strip()
    if not payload or payload == "[DONE]":
        return None
    try:
        return json.loads(payload)
    except json.JSONDecodeError:
        return None
