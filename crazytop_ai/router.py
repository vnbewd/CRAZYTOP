"""Router: chọn provider, tự nhảy khi lỗi/hết quota, lưu lịch sử dùng chung.

Điểm quan trọng:
- Không có "provider chính". Tất cả đều là bậc thang.
- Hết quota (429) -> cooldown dài, tự nhảy, không chặn người dùng.
- Lỗi mạng/5xx -> thử lại 1 lần với cùng provider, rồi nhảy.
- Xếp hạng theo tốc độ đo thật (EMA TTFT) + phạt nhẹ provider tốn tiền,
  nên bậc free luôn được ưu tiên trừ khi chậm hơn hẳn.
"""
from __future__ import annotations

import asyncio
import time
from typing import Any, Awaitable, Callable

from . import context as ctx
from .config import RouterConfig, load_env
from .providers import build
from .providers.base import BaseProvider
from .store import Store
from .types import Attempt, ChatResult, ProviderError, Usage

TokenCallback = Callable[[str], Awaitable[None] | None]

# provider tốn tiền bị cộng "phí" quy đổi ra ms khi xếp hạng,
# để bậc free luôn thắng nếu chênh lệch tốc độ không lớn
PAID_PENALTY_MS = 800.0
UNKNOWN_TTFT_MS = 1500.0


class Router:
    def __init__(self, cfg: RouterConfig | None = None, store: Store | None = None) -> None:
        load_env()
        self.cfg = cfg or RouterConfig()
        self.store = store or Store(self.cfg.db_path)
        self._providers: dict[str, BaseProvider] = {}
        for name, pcfg in self.cfg.providers.items():
            if pcfg.ready:
                try:
                    self._providers[name] = build(pcfg)
                except ValueError:
                    continue

    # ---------- xếp hạng ----------
    def _rank(self) -> list[str]:
        """Danh sách provider sẽ thử, theo thứ tự tốt nhất trước."""
        avail: list[tuple[float, int, str]] = []
        for idx, name in enumerate(self.cfg.order):
            prov = self._providers.get(name)
            if prov is None:
                continue
            cfg = self.cfg.providers[name]
            if cfg.daily_limit and self.store.used_today(name) >= cfg.daily_limit:
                continue
            if self.store.is_cooling(name):
                continue
            score = float(idx)  # mặc định: theo thứ tự khai báo
            if self.cfg.prefer_fastest:
                h = self.store.health(name)
                predicted = h["ttft_ema"] or h["latency_ema"] or UNKNOWN_TTFT_MS
                penalty = PAID_PENALTY_MS if (cfg.price_in or cfg.price_out) else 0.0
                score = predicted + penalty
                # Chưa từng thử lần nào -> cho lên đầu đúng một lần để lấy số đo.
                # Không có bước này thì provider mới thêm không bao giờ được đo,
                # và mãi bị xếp sau provider đã có số (dù nó chậm hơn).
                if h["success"] == 0 and h["fail"] == 0:
                    score = -1.0 + idx * 0.01
                # provider đang lỗi liên tiếp bị đẩy xuống
                score += h["fail_streak"] * 400
            avail.append((score, idx, name))
        avail.sort(key=lambda x: (x[0], x[1]))
        return [n for _, _, n in avail]

    # ---------- gọi ----------
    async def chat(
        self,
        session_id: str,
        user_text: str,
        *,
        system_prompt: str | None = None,
        on_token: TokenCallback | None = None,
        persist: bool = True,
    ) -> ChatResult:
        """Gửi một lượt hội thoại, tự chọn provider, trả kết quả cuối."""
        self.store.ensure_session(session_id)
        history = self.store.history(session_id, limit=self.cfg.max_history_messages + 8)

        chain = self._rank()
        if not chain:
            raise ProviderError(
                "router",
                "không có provider nào sẵn sàng (thiếu API key / đang cooldown / hết quota ngày)",
            )

        attempts: list[Attempt] = []
        last_error: Exception | None = None

        for name in chain:
            prov = self._providers[name]
            cfg = self.cfg.providers[name]
            messages, trimmed = ctx.build_context(
                history,
                system_prompt,
                user_text,
                max_context=cfg.max_context,
                max_messages=self.cfg.max_history_messages,
                reserve_tokens=self.cfg.reserve_tokens + self.cfg.max_tokens // 4,
            )
            for try_idx in range(self.cfg.max_retries_per_provider + 1):
                attempt = Attempt(provider=name, model=cfg.model)
                t0 = time.perf_counter()
                try:
                    text, usage, ttft = await prov.chat(
                        messages,
                        temperature=self.cfg.temperature,
                        max_tokens=self.cfg.max_tokens,
                        on_token=on_token,
                    )
                    total_ms = (time.perf_counter() - t0) * 1000
                    if not usage.tokens_in:
                        usage.tokens_in = ctx.messages_tokens(messages)
                    if not usage.tokens_out:
                        usage.tokens_out = ctx.estimate_tokens(text)

                    attempt.ok = True
                    attempt.ttft_ms = ttft
                    attempt.total_ms = total_ms
                    attempts.append(attempt)

                    self.store.record_success(name, total_ms, ttft)
                    self.store.log_tokens(name, usage.tokens_in, usage.tokens_out, total_ms)

                    if persist:
                        self.store.add_message(session_id, "user", user_text)
                        self.store.add_message(
                            session_id,
                            "assistant",
                            text,
                            provider=name,
                            model=cfg.model,
                            tokens=usage.tokens_out,
                        )

                    return ChatResult(
                        text=text,
                        provider=name,
                        model=cfg.model,
                        usage=usage,
                        ttft_ms=ttft,
                        total_ms=total_ms,
                        attempts=attempts,
                        trimmed=trimmed,
                    )
                except ProviderError as exc:
                    last_error = exc
                    attempt.error = str(exc)
                    attempt.status = exc.status
                    attempts.append(attempt)
                    if exc.retryable and try_idx < self.cfg.max_retries_per_provider:
                        await asyncio.sleep(self.cfg.retry_backoff * (try_idx + 1))
                        continue
                    cooldown = (
                        exc.retry_after
                        if exc.retry_after
                        else (self.cfg.cooldown_quota if (exc.quota or exc.status == 429) else self.cfg.cooldown_error)
                    )
                    self.store.record_failure(name, str(exc), cooldown)
                    break
                except Exception as exc:  # lỗi lạ: coi như provider hỏng, nhảy tiếp
                    last_error = exc
                    attempt.error = f"unexpected: {exc}"
                    attempts.append(attempt)
                    self.store.record_failure(name, attempt.error, self.cfg.cooldown_error)
                    break

        raise ProviderError(
            "router",
            f"tất cả provider đều thất bại ({len(attempts)} lần thử): {last_error}",
        )

    # ---------- tiện ích ----------
    def status(self) -> dict[str, Any]:
        rows = []
        for name in self.cfg.order:
            cfg = self.cfg.providers.get(name)
            if not cfg:
                continue
            h = self.store.health(name)
            rows.append(
                {
                    "provider": name,
                    "model": cfg.model,
                    "ready": cfg.ready,
                    "key_source": cfg.key_source,
                    "used_today": self.store.used_today(name),
                    "daily_limit": cfg.daily_limit or None,
                    "cooldown_s": max(0, round(h["cooldown_until"] - time.time(), 1)),
                    "ttft_ema_ms": round(h["ttft_ema"], 1) if h["ttft_ema"] else None,
                    "ok": h["success"],
                    "fail": h["fail"],
                    "last_error": h["last_error"][:120],
                }
            )
        return {"db": self.store.path, "chain": self._rank(), "providers": rows}

    async def aclose(self) -> None:
        from .providers.base import ClientPool

        await ClientPool.aclose_all()
        self.store.close()
