# -*- coding: utf-8 -*-
"""Vòng gửi tin nền của bot: nhặt outbox → gửi Telegram → đánh dấu.

Vì sao tách khỏi luồng trả lời: não chạy việc hẹn giờ / sự kiện ở server, nó chỉ
XẾP tin vào outbox. Bot nhặt và gửi, kể cả khi người dùng đã tắt app hay não vừa
chạy xong. Gửi lỗi thì outbox tự hẹn thử lại (5s, 10s, 20s … tối đa 10 phút).

Không bao giờ để luồng này làm chết bot: mọi lỗi đều nuốt + log.
"""
from __future__ import annotations

import logging
import tempfile
import threading
import time
from pathlib import Path

from . import agent_api

log = logging.getLogger(__name__)

_INTERVAL = 3.0      # giây giữa 2 lần nhặt tin
_BATCH = 10          # tối đa số tin mỗi lần
_started = False
_lock = threading.Lock()


def _send_one(bot, item: dict) -> None:
    chat_id = int(item.get("chat_id") or 0)
    if not chat_id:
        agent_api.mark_fail(int(item.get("id") or 0), "thiếu chat_id")
        return

    reply_to = int(item.get("reply_to") or 0) or None
    kind = (item.get("kind") or "message").lower()

    if kind == "document":
        name = (item.get("file_name") or "tai-lieu.txt").strip()
        content = item.get("text") or ""
        path = Path(tempfile.gettempdir()) / f"crazytop_{int(item.get('id') or 0)}_{name}"
        try:
            path.write_text(content, encoding="utf-8-sig")
            with path.open("rb") as fp:
                bot.send_document(
                    chat_id,
                    fp,
                    visible_file_name=name,
                    caption=(item.get("caption") or "")[:1024] or None,
                )
        finally:
            try:
                if path.exists():
                    path.unlink()
            except Exception:  # noqa: BLE001
                pass
        return

    text = (item.get("text") or "").strip()
    if not text:
        agent_api.mark_sent(int(item.get("id") or 0))
        return

    # Telegram giới hạn 4096 ký tự/tin → cắt theo đoạn
    from .handlers import split_text  # import muộn để tránh vòng lặp import

    chunks = split_text(text, 3900) or [text]
    for i, chunk in enumerate(chunks):
        bot.send_message(
            chat_id,
            chunk,
            reply_to_message_id=reply_to if i == 0 else None,
        )


def _loop(bot) -> None:
    log.info("outbox sender: chay nen (moi %.1fs)", _INTERVAL)
    while True:
        try:
            items = agent_api.pick_outbox(_BATCH)
            for item in items:
                oid = int(item.get("id") or 0)
                try:
                    _send_one(bot, item)
                except Exception as e:  # noqa: BLE001 — 1 tin loi khong duoc chan ca lo
                    log.warning("outbox #%s gui loi: %s", oid, e)
                    agent_api.mark_fail(oid, str(e))
                else:
                    agent_api.mark_sent(oid)
        except Exception as e:  # noqa: BLE001
            log.warning("outbox loop loi: %s", e)
        time.sleep(_INTERVAL)


def start(bot) -> threading.Thread | None:
    """Bật luồng gửi nền đúng 1 lần cho mỗi process."""
    global _started
    with _lock:
        if _started:
            return None
        _started = True
    t = threading.Thread(target=_loop, args=(bot,), name="outbox-sender", daemon=True)
    t.start()
    return t
