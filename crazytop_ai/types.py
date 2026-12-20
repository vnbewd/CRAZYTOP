"""Kiểu dữ liệu dùng chung cho toàn bộ router."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


class ProviderError(Exception):
    """Lỗi từ một provider.

    retryable=True  -> thử lại cùng provider sau một khoảng ngắn (lỗi mạng, 5xx)
    retryable=False -> bỏ qua provider này ngay, nhảy sang provider kế
    """

    def __init__(
        self,
        provider: str,
        message: str,
        *,
        status: int | None = None,
        retryable: bool = False,
        retry_after: float | None = None,
        quota: bool = False,
    ) -> None:
        super().__init__(f"[{provider}] {message}")
        self.provider = provider
        self.status = status
        self.retryable = retryable
        self.retry_after = retry_after
        self.quota = quota  # hết quota / 429 -> cooldown lâu


@dataclass
class Usage:
    tokens_in: int = 0
    tokens_out: int = 0


@dataclass
class Attempt:
    """Một lần thử với một provider (kể cả khi thất bại)."""

    provider: str
    model: str = ""
    ok: bool = False
    error: str | None = None
    status: int | None = None
    ttft_ms: float | None = None
    total_ms: float | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "model": self.model,
            "ok": self.ok,
            "error": self.error,
            "status": self.status,
            "ttft_ms": round(self.ttft_ms, 1) if self.ttft_ms else None,
            "total_ms": round(self.total_ms, 1) if self.total_ms else None,
        }


@dataclass
class ChatResult:
    text: str
    provider: str
    model: str
    usage: Usage = field(default_factory=Usage)
    ttft_ms: float | None = None
    total_ms: float | None = None
    attempts: list[Attempt] = field(default_factory=list)
    trimmed: int = 0  # số message cũ bị cắt khỏi context

    @property
    def tokens_per_second(self) -> float | None:
        if not self.total_ms or not self.usage.tokens_out:
            return None
        return self.usage.tokens_out / (self.total_ms / 1000)

    def as_dict(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "model": self.model,
            "text": self.text,
            "usage": {"in": self.usage.tokens_in, "out": self.usage.tokens_out},
            "ttft_ms": round(self.ttft_ms, 1) if self.ttft_ms else None,
            "total_ms": round(self.total_ms, 1) if self.total_ms else None,
            "tokens_per_second": round(self.tokens_per_second, 1) if self.tokens_per_second else None,
            "trimmed": self.trimmed,
            "attempts": [a.as_dict() for a in self.attempts],
        }
