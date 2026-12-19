# -*- coding: utf-8 -*-
"""Test end-to-end cho Brain: chuỗi giảm cấp + stream + tool protocol.

Chạy: python3 tests/test_e2e.py

Khác tests/test_brain.py: file kia test hàm thuần. File này dựng provider GIẢ
(không gọi mạng, không cần key) rồi bơm vào Brain để kiểm tra đúng thứ sẽ xảy ra
trên production:

  1. Provider đầu trả 429  → ghi cooldown, nhảy provider 2, vẫn trả lời được
  2. Provider đầu trả 500  → thử lại 1 lần rồi nhảy
  3. Tất cả cloud chết     → chuyển local (và local cũng chết thì báo lỗi rõ)
  4. Stream: chữ về từng ký tự, thẻ [TOOL: …] không lọt ra cho người dùng
  5. Stream: model gọi tool → server nhận đúng tool_calls để chạy
  6. Context bị cắt khi provider có max_context nhỏ

Đây là phần "chứng minh chạy được" — không phải nói suông.
"""
from __future__ import annotations

import asyncio
import os
import time
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# phải set TRƯỚC khi import brain: local phải fail nhanh, không treo test
os.environ.setdefault("BRAIN_LOCAL_TIMEOUT", "1.0")
os.environ.setdefault("OLLAMA_URL", "http://127.0.0.1:9")   # cổng chắc chắn đóng
os.environ.setdefault("CRAZYTOP_TELEMETRY", "0")            # test không ghi rác

from app.brain import Brain  # noqa: E402
from crazytop_ai.config import ProviderConfig, RouterConfig  # noqa: E402
from crazytop_ai.providers.base import BaseProvider  # noqa: E402
from crazytop_ai.router import Router  # noqa: E402
from crazytop_ai.store import Store  # noqa: E402
from crazytop_ai.types import ProviderError, Usage  # noqa: E402

PASS = 0
FAIL = 0
FAILS: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  ok   {name}")
    else:
        FAIL += 1
        FAILS.append(f"{name} — {detail}")
        print(f"  FAIL {name}  {detail}")


class FakeProvider(BaseProvider):
    """Provider giả: mỗi lượt lấy 1 hành động trong script.

    ("raise", ProviderError) → ném
    ("text", "nội dung")     → trả chữ, stream từng ký tự nếu có on_token
    """

    kind = "openai"

    def __init__(self, name: str, script: list[tuple], delay: float = 0.0) -> None:
        super().__init__(
            ProviderConfig(name=name, kind="openai", base_url="http://fake", model=f"{name}-v1", timeout=5)
        )
        self.script = list(script)
        self.calls = 0
        self.delay = delay  # giây, mô phỏng nhà chậm chữ đầu

    async def chat(self, messages, *, temperature=0.3, max_tokens=1000, on_token=None):
        self.calls += 1
        if not self.script:
            raise ProviderError(self.name, "hết script", retryable=False)
        kind, payload = self.script.pop(0)

        if kind == "raise":
            raise payload
        if kind == "hang":
            await asyncio.sleep(10)
            return "", Usage(), 0.0

        text: str = payload
        if self.delay:
            await asyncio.sleep(self.delay)
        if on_token is not None:
            for ch in text:
                r = on_token(ch)
                if asyncio.iscoroutine(r):
                    await r
        return text, Usage(tokens_in=120, tokens_out=max(1, len(text) // 3)), 180.0


def make_brain(providers: dict[str, FakeProvider], *, order: list[str] | None = None) -> Brain:
    """Bơm provider giả vào Router thật (giữ nguyên logic xếp hạng/cooldown)."""
    tmp = tempfile.mkdtemp(prefix="brain-e2e-")
    cfg = RouterConfig(
        db_path=os.path.join(tmp, "router.db"),
        order=order or list(providers),
        prefer_fastest=False,          # để thứ tự tất định
        max_retries_per_provider=1,
        retry_backoff=0.0,
        cooldown_error=5,
        cooldown_quota=60,
        temperature=0.3,
        max_tokens=256,
    )
    for name in providers:
        cfg.providers[name] = providers[name].cfg

    r = Router(cfg=cfg, store=Store(cfg.db_path))
    r._providers = dict(providers)          # thay bằng provider giả
    b = Brain()
    b._router = r
    b._local_only = False
    return b


# ============================================================ 1
async def test_429_fallback() -> None:
    print("\n[1] provider đầu 429 → nhảy provider 2")

    a = FakeProvider("p1", [("raise", ProviderError("p1", "rate limited", status=429, quota=True))])
    b = FakeProvider("p2", [("text", "Câu trả lời từ provider 2, đủ dài để không bị trừ điểm chất lượng.")])
    brain = make_brain({"p1": a, "p2": b})

    msg = await brain.complete([{"role": "user", "content": "hỏi gì đó"}], allow_cloud=True)
    check("trả lời được sau khi 429", "provider 2" in msg["content"], str(msg))
    check("đã thử provider 1", a.calls == 1)
    check("provider 2 trả lời", b.calls == 1)
    check("last_provider = p2", brain.provider == "p2")
    check(
        "p1 bị cooldown",
        brain._router.store.is_cooling("p1") is True,
        str(brain._router.store.health("p1")),
    )


# ============================================================ 2
async def test_500_retry() -> None:
    print("\n[2] provider đầu 500 → thử lại rồi mới nhảy")

    a = FakeProvider(
        "p1",
        [
            ("raise", ProviderError("p1", "server error", status=500, retryable=True)),
            ("raise", ProviderError("p1", "server error", status=500, retryable=True)),
        ],
    )
    b = FakeProvider("p2", [("text", "Provider 2 trả lời sau khi provider 1 chết hai lần liên tiếp.")])
    brain = make_brain({"p1": a, "p2": b})

    msg = await brain.complete([{"role": "user", "content": "hỏi"}], allow_cloud=True)
    check("vẫn có câu trả lời", "Provider 2" in msg["content"], str(msg))
    check("p1 được thử 2 lần", a.calls == 2, f"calls={a.calls}")


# ============================================================ 3
async def test_all_dead() -> None:
    print("\n[3] tất cả cloud chết → báo lỗi rõ (không treo)")

    a = FakeProvider("p1", [("raise", ProviderError("p1", "401", status=401))])
    brain = make_brain({"p1": a})

    err = None
    try:
        await brain.complete([{"role": "user", "content": "hỏi"}], allow_cloud=True)
    except Exception as exc:  # noqa: BLE001
        err = exc
    check("có ném lỗi", err is not None, "không ném gì")
    check("lỗi nói rõ local cũng chết", err is not None and "ollama" in str(err).lower(), str(err)[:120])


# ============================================================ 4
async def test_stream_clean() -> None:
    print("\n[4] stream thường → chữ về đúng, không lẫn rác")

    a = FakeProvider("p1", [("text", "Xin chào bạn, đây là câu trả lời theo kiểu stream.")])
    brain = make_brain({"p1": a})

    pieces: list[str] = []
    done = False
    async for chunk in brain.stream([{"role": "user", "content": "chào"}], allow_cloud=True):
        msg = chunk.get("message") or {}
        if msg.get("content"):
            pieces.append(msg["content"])
        if chunk.get("done"):
            done = True
            break

    joined = "".join(pieces)
    check("nhận đủ chữ", joined == "Xin chào bạn, đây là câu trả lời theo kiểu stream.", repr(joined))
    check("có sự kiện done", done)
    check("không lộ ký tự lạ", "[" not in joined)


# ============================================================ 5
async def test_stream_tool() -> None:
    print("\n[5] stream + model gọi tool → thẻ bị lọc, tool_calls đúng")

    a = FakeProvider("p1", [("text", 'Mình kiểm tra ngay.\n[TOOL: fetch_url {"url": "https://a.com"}]\n')])
    brain = make_brain({"p1": a})

    pieces: list[str] = []
    calls: list = []
    async for chunk in brain.stream([{"role": "user", "content": "xem link"}], allow_cloud=True):
        msg = chunk.get("message") or {}
        if msg.get("content"):
            pieces.append(msg["content"])
        if msg.get("tool_calls"):
            calls = msg["tool_calls"]
        if chunk.get("done"):
            break

    joined = "".join(pieces)
    check("thẻ tool không lọt ra", "[TOOL:" not in joined, repr(joined))
    check("giữ phần chữ có nghĩa", "Mình kiểm tra ngay" in joined, repr(joined))
    check("parse được tool_calls", len(calls) == 1, str(calls))
    check(
        "tool_calls đúng format Ollama",
        calls and calls[0]["type"] == "function" and calls[0]["function"]["name"] == "fetch_url",
        str(calls),
    )
    check("tham số đúng", calls and calls[0]["function"]["arguments"].get("url") == "https://a.com", str(calls))


# ============================================================ 6
async def test_context_trim() -> None:
    print("\n[6] context nhỏ → tự cắt lịch sử, vẫn giữ system + câu mới")

    seen: dict = {}

    class Spy(FakeProvider):
        async def chat(self, messages, **kw):
            seen["messages"] = [dict(m) for m in messages]
            return await super().chat(messages, **kw)

    spy = Spy("p1", [("text", "Trả lời ngắn gọn sau khi đã cắt bớt lịch sử.")])
    brain = make_brain({"p1": spy})
    brain._router.cfg.providers["p1"].max_context = 900       # context bé

    history = [{"role": "system", "content": "S" * 200}]
    for i in range(40):
        history.append({"role": "user", "content": f"câu {i} " + "x" * 100})
        history.append({"role": "assistant", "content": f"đáp {i} " + "y" * 100})

    await brain.complete(history, allow_cloud=True)

    got = seen.get("messages", [])
    total = sum(len(m.get("content", "")) for m in got)
    check("đã gửi ít message hơn", len(got) < len(history), f"{len(got)}/{len(history)}")
    check("không vượt context xa", total < 900 * 3, f"{total} ký tự")
    check("giữ system", got and got[0]["role"] == "system")
    check("giữ câu cuối", got and "đáp 39" in got[-1]["content"], str(got[-1])[:60])


# ============================================================ 7
async def test_local_only() -> None:
    print("\n[7] BRAIN_LOCAL_ONLY=1 → không chạm cloud")

    a = FakeProvider("p1", [("text", "không được gọi")])
    brain = make_brain({"p1": a})
    brain._local_only = True

    try:
        await brain.complete([{"role": "user", "content": "hỏi"}], allow_cloud=True)
    except Exception:  # noqa: BLE001
        pass
    check("không gọi provider cloud", a.calls == 0, f"calls={a.calls}")


# ============================================================ 8
async def test_hedge() -> None:
    """Hedge: chat riêng đua 2 nhà → chữ đầu của nhà NHANH; nhóm đi tuần tự."""
    print("\n[8] hedge — chat riêng đua, nhóm tuần tự")

    slow = FakeProvider("cham", [("text", "Chậm. " * 30)], delay=1.0)
    fast = FakeProvider("nhanh", [("text", "Nhanh. " * 30)], delay=0.02)
    brain = make_brain({"cham": slow, "nhanh": fast})
    brain._hedge_mode = "auto"
    brain._hedge_delay = 0.2
    brain._hedge_candidates = 2

    # --- chat riêng: phải lấy chữ từ nhà nhanh, và phải nhanh ---
    # stream trả về TỪNG KÝ TỰ, nên gom đủ 5 ký tự rồi mới so
    t0 = time.perf_counter()
    first = ""
    async for chunk in brain.stream(
        [{"role": "user", "content": "hỏi"}], chat_type="private"
    ):
        first += (chunk.get("message") or {}).get("content") or ""
        if len(first) >= 5:
            break
    dt_private = time.perf_counter() - t0
    check("private: có chữ đầu", first is not None)
    check("private: chữ đầu từ nhà nhanh", "Nhanh" in (first or ""), str(first)[:20])
    check("private: chữ đầu < 0,8s (đã đua)", dt_private < 0.8, f"{dt_private:.2f}s")
    check("private: nhà chậm bị huỷ", slow.calls == 1, f"calls={slow.calls}")

    # --- nhóm: tuần tự, phải chờ nhà đầu ---
    slow2 = FakeProvider("cham", [("text", "Chậm. " * 30)], delay=0.9)
    fast2 = FakeProvider("nhanh", [("text", "Nhanh. " * 30)], delay=0.02)
    brain2 = make_brain({"cham": slow2, "nhanh": fast2})
    brain2._hedge_mode = "auto"
    brain2._hedge_delay = 0.2

    t0 = time.perf_counter()
    first2 = ""
    async for chunk in brain2.stream(
        [{"role": "user", "content": "hỏi"}], chat_type="group"
    ):
        first2 += (chunk.get("message") or {}).get("content") or ""
        if len(first2) >= 5:
            break
    dt_group = time.perf_counter() - t0
    check("group: chữ đầu từ nhà đầu (tuần tự)", "Chậm" in (first2 or ""), str(first2)[:20])
    check("group: phải chờ >= 0,8s", dt_group >= 0.8, f"{dt_group:.2f}s")
    check("group: nhà 2 không bị gọi", fast2.calls == 0, f"calls={fast2.calls}")


# ============================================================ main
async def main_async() -> int:
    print("=" * 72)
    print("CRAZYTOP BRAIN v3.0 — end-to-end (provider giả, không cần mạng/API key)")
    print("=" * 72)

    await test_429_fallback()
    await test_500_retry()
    await test_all_dead()
    await test_stream_clean()
    await test_stream_tool()
    await test_context_trim()
    await test_local_only()
    await test_hedge()

    print("\n" + "=" * 72)
    total = PASS + FAIL
    print(f"KẾT QUẢ: {PASS}/{total} pass, {FAIL} fail")
    if FAILS:
        print("\nChi tiết lỗi:")
        for f in FAILS:
            print(f"  - {f}")
        return 1
    print("Tất cả test pass.")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main_async()))
