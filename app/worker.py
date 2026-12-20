"""Vòng lặp nền của server: nhặt việc hẹn giờ + sự kiện rồi chạy.

Bật bằng biến môi trường `ALWAYS_ON=1` (mặc định BẬT). Tắt thì chỉ còn /chat
thuần — dùng khi chạy test hoặc khi muốn tách riêng tiến trình worker.

An toàn khi chạy nhiều worker uvicorn: mỗi việc được GIÀNH bằng UPDATE có điều
kiện (BEGIN IMMEDIATE) nên không bao giờ chạy 2 lần.

v3.3 thêm 2 việc bảo trì (đây là chỗ bản v3.2 còn thiếu):
  - `release_stale`: trả lại việc bị treo khi process chết giữa chừng.
  - `retry_failed`: việc hỏng vì model/mạng chập được đưa lại hàng đợi có
    giãn cách, thay vì mất luôn công của người dùng.
Và nhịp tim (`stats()`) để /agent/stats cho biết não còn quét hay đã đứng.
"""
from __future__ import annotations

import asyncio
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import agent  # noqa: E402

ENABLED = os.getenv("ALWAYS_ON", "1") == "1"
INTERVAL = float(os.getenv("ALWAYS_ON_INTERVAL", "5"))
PURGE_EVERY = float(os.getenv("ALWAYS_ON_PURGE_HOURS", "24")) * 3600
KEEP_DAYS = int(os.getenv("ALWAYS_ON_KEEP_DAYS", "14"))
# Quét việc treo thường xuyên (rẻ, chỉ 1 câu UPDATE); retry thì thưa hơn.
STALE_EVERY = float(os.getenv("ALWAYS_ON_STALE_SECONDS", "60"))
RETRY_EVERY = float(os.getenv("ALWAYS_ON_RETRY_SECONDS", "120"))
RETRY_BACKOFF = float(os.getenv("AGENT_RETRY_BACKOFF", "60"))

_task: asyncio.Task | None = None
_last_purge = 0.0
_last_stale = 0.0
_last_retry = 0.0

# Nhịp tim — /agent/stats đọc để biết vòng quét còn sống hay đã chết.
STATE: dict[str, object] = {
    "enabled": ENABLED,
    "interval": INTERVAL,
    "ticks": 0,
    "errors": 0,
    "started_at": 0.0,
    "last_tick_at": 0.0,
    "last_ok_at": 0.0,
    "last_error": "",
    "released_stale": 0,
    "retried": 0,
}


def stats() -> dict:
    """Ảnh chụp nhịp tim (không lộ gì ngoài số đếm/thời điểm)."""
    now = time.time()
    out = dict(STATE)
    last = float(out.get("last_tick_at") or 0)
    out["seconds_since_tick"] = round(now - last, 1) if last else None
    out["alive"] = bool(last) and (now - last) < max(60.0, INTERVAL * 12)
    return out


async def _maintenance(now: float) -> None:
    """Dọn dẹp định kỳ: việc treo + việc lỗi + lịch sử cũ."""
    global _last_purge, _last_stale, _last_retry

    if now - _last_stale >= STALE_EVERY:
        _last_stale = now
        try:
            n = agent.release_stale(now)
            if n:
                STATE["released_stale"] = int(STATE["released_stale"]) + n
                print(f"[always-on] trả lại {n} việc treo", flush=True)
        except Exception as e:  # noqa: BLE001
            print(f"[always-on] release_stale lỗi: {e}", flush=True)

    if now - _last_retry >= RETRY_EVERY:
        _last_retry = now
        try:
            r = agent.retry_failed(backoff=RETRY_BACKOFF)
            n = int(r.get("timers", 0)) + int(r.get("events", 0))
            if n:
                STATE["retried"] = int(STATE["retried"]) + n
                print(f"[always-on] thử lại {n} việc lỗi", flush=True)
        except Exception as e:  # noqa: BLE001
            print(f"[always-on] retry_failed lỗi: {e}", flush=True)

    if now - _last_purge > PURGE_EVERY:
        _last_purge = now
        try:
            n = agent.purge(KEEP_DAYS)
            if n:
                print(f"[always-on] dọn {n} bản ghi cũ", flush=True)
        except Exception as e:  # noqa: BLE001
            print(f"[always-on] purge lỗi: {e}", flush=True)


async def _loop() -> None:
    from app import cycle

    print(f"[always-on] bật, quét mỗi {INTERVAL:g}s, DB={agent.DB_PATH}", flush=True)
    STATE["started_at"] = time.time()
    _last_stale = _last_retry = _last_purge = 0.0
    while True:
        try:
            await cycle.tick()
            STATE["ticks"] = int(STATE["ticks"]) + 1
            STATE["last_ok_at"] = time.time()
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001 — vòng lặp không bao giờ được chết
            STATE["errors"] = int(STATE["errors"]) + 1
            STATE["last_error"] = str(e)[:300]
            print(f"[always-on] tick lỗi: {e}", flush=True)
        STATE["last_tick_at"] = time.time()

        try:
            await _maintenance(time.time())
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            print(f"[always-on] bảo trì lỗi: {e}", flush=True)

        await asyncio.sleep(INTERVAL)


def start() -> None:
    global _task
    if not ENABLED or _task is not None:
        return
    try:
        _task = asyncio.get_running_loop().create_task(_loop())
    except RuntimeError:
        _task = None


async def stop() -> None:
    """Dừng vòng quét.

    Lưu ý: việc đang chạy dở sẽ bị bỏ giữa chừng, nhưng KHÔNG mất — nó vẫn ở
    trạng thái 'running' trong SQLite, lần khởi động sau `release_stale` trả lại
    hàng đợi. Đó là lý do phải có lease, không được xoá việc khi tắt.
    """
    global _task
    if _task is None:
        return
    _task.cancel()
    try:
        await _task
    except (asyncio.CancelledError, Exception):  # noqa: BLE001
        pass
    _task = None
