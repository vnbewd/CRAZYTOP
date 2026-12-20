"""Chạy các run tự động: hẹn giờ (timer) + hộp thư sự kiện (event).

Vì sao tách khỏi server và bot:
  - Bot (telebot, polling) chỉ lo NHẬN và GỬI tin — nhẹ, không được chết vì model chậm.
  - Server (FastAPI) giữ não + vòng lặp này. Não chết thì bot vẫn nhận tin; nhưng
    lịch hẹn vẫn nằm trong SQLite nên bật lại là chạy tiếp, không mất việc.

Mỗi run là 1 lượt ngắn: trigger → não → outbox. Không có vòng lặp vô tận kiểu
"agent tự suy nghĩ mãi" — mỗi việc xong là dừng, tránh đốt token vô ích.
"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import agent  # noqa: E402

BATCH = int(os.getenv("AGENT_BATCH", "3"))
MAX_ANSWER = int(os.getenv("AGENT_MAX_ANSWER", "6000"))


def _clean_answer(text: str) -> str:
    t = (text or "").strip()
    if not t:
        return ""
    return t[:MAX_ANSWER]


async def run_timer(row: dict) -> dict:
    """Chạy 1 việc hẹn giờ rồi đẩy kết quả vào outbox (bot sẽ gửi)."""
    from app import pipeline

    t0 = time.time()
    tid = int(row["id"])
    chat_id = int(row["chat_id"] or 0)
    user_id = int(row["user_id"] or 0)
    lang = row.get("lang") or "vi"
    payload = row.get("payload") or ""

    try:
        answer = await pipeline.run_autonomous(
            payload,
            lang=lang,
            user_id=user_id,
            chat_id=chat_id,
            trigger={"source": "timer", "kind": row.get("kind") or "remind", "id": tid},
        )
    except Exception as e:  # noqa: BLE001 — 1 việc lỗi không được làm chết vòng lặp
        agent.finish_timer(tid, ok=False, result=str(e))
        agent.log_run(
            "timer", user_id=user_id, chat_id=chat_id, text=payload,
            status="error", error=str(e), started_at=t0,
        )
        return {"ok": False, "id": tid, "error": str(e)}

    text = _clean_answer(answer)
    if text and chat_id:
        agent.enqueue(chat_id, text, user_id=user_id, origin=f"timer:{tid}")
        agent.finish_timer(tid, ok=True, result=text[:500])
        ok = True
    else:
        agent.finish_timer(tid, ok=False, result="model trả rỗng")
        ok = False

    agent.log_run(
        "timer", user_id=user_id, chat_id=chat_id, text=payload, answer=text,
        status="ok" if ok else "empty", started_at=t0,
    )
    return {"ok": ok, "id": tid, "answer_len": len(text)}


async def run_event(row: dict) -> dict:
    """Chạy 1 sự kiện từ hộp thư (webhook, tin từ hệ thống khác, cron ngoài...)."""
    from app import pipeline

    t0 = time.time()
    eid = int(row["id"])
    chat_id = int(row["chat_id"] or 0)
    user_id = int(row["user_id"] or 0)
    lang = row.get("lang") or "vi"
    payload = row.get("payload") or ""

    try:
        answer = await pipeline.run_autonomous(
            payload,
            lang=lang,
            user_id=user_id,
            chat_id=chat_id,
            trigger={
                "source": row.get("source") or "api",
                "kind": row.get("etype") or "message",
                "id": eid,
            },
        )
    except Exception as e:  # noqa: BLE001
        agent.finish_event(eid, ok=False, result=str(e))
        agent.log_run(
            "event", user_id=user_id, chat_id=chat_id, text=payload,
            status="error", error=str(e), started_at=t0,
        )
        return {"ok": False, "id": eid, "error": str(e)}

    text = _clean_answer(answer)
    if text and chat_id:
        agent.enqueue(chat_id, text, user_id=user_id, origin=f"event:{eid}")
    agent.finish_event(eid, ok=bool(text), result=text[:500])
    agent.log_run(
        "event", user_id=user_id, chat_id=chat_id, text=payload, answer=text,
        status="ok" if text else "empty", started_at=t0,
    )
    return {"ok": bool(text), "id": eid, "answer_len": len(text)}


async def tick(*, batch: int = BATCH) -> dict:
    """1 nhịp: nhặt việc tới giờ + sự kiện mới, chạy tuần tự (không bắn song song)."""
    result = {"timers": 0, "events": 0, "errors": 0}

    for row in agent.claim_timers(batch):
        r = await run_timer(row)
        result["timers"] += 1
        if not r.get("ok"):
            result["errors"] += 1

    for row in agent.claim_events(batch):
        r = await run_event(row)
        result["events"] += 1
        if not r.get("ok"):
            result["errors"] += 1

    return result
