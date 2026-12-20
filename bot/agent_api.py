# -*- coding: utf-8 -*-
"""Cầu nối bot ↔ kho việc của não: hẹn giờ + outbox.

Vì sao phải có lớp này: bot có thể chạy CÙNG máy với server (đa số) hoặc KHÁC máy.
- Cùng máy: gọi thẳng core.agent (nhanh, không cần mạng).
- Khác máy: gọi HTTP /agent/* tới AI_URL.
Thử HTTP trước, hỏng thì rơi về gọi thẳng, cuối cùng mới báo lỗi.
Bot không bao giờ chết vì não tắt.
"""
from __future__ import annotations

import logging

import httpx

from . import config

log = logging.getLogger(__name__)


def _headers() -> dict:
    h = {"Content-Type": "application/json"}
    if config.AI_TOKEN:
        h["Authorization"] = f"Bearer {config.AI_TOKEN}"
    return h


def _get(path: str, params: dict | None = None) -> dict | None:
    try:
        with httpx.Client(timeout=8) as c:
            r = c.get(f"{config.AI_URL}{path}", params=params or {}, headers=_headers())
            r.raise_for_status()
            data = r.json()
            return data if isinstance(data, dict) else None
    except Exception as e:  # noqa: BLE001
        log.debug("agent GET %s loi: %s", path, e)
        return None


def _post(path: str, body: dict | None = None, params: dict | None = None) -> dict | None:
    try:
        with httpx.Client(timeout=15) as c:
            r = c.post(
                f"{config.AI_URL}{path}", json=body or {}, params=params or {}, headers=_headers()
            )
            r.raise_for_status()
            data = r.json()
            return data if isinstance(data, dict) else None
    except Exception as e:  # noqa: BLE001
        log.debug("agent POST %s loi: %s", path, e)
        return None


def _local():
    """Gọi thẳng module agent khi bot ở cùng máy với não."""
    from core import agent as A

    return A


# ---------------------------------------------------------------- hẹn giờ

def set_timer(user_id: int, chat_id: int, when: str, payload: str, *, kind: str = "remind",
              repeat_secs: int = 0, lang: str = "vi") -> dict:
    body = {
        "user_id": int(user_id or 0), "chat_id": int(chat_id or 0), "when": str(when),
        "payload": payload, "kind": kind, "repeat_secs": int(repeat_secs or 0), "lang": lang,
    }
    res = _post("/agent/timers", body)
    if res is not None:
        return res
    try:
        A = _local()
        return A.set_timer(
            user_id, chat_id, when, payload, kind=kind, repeat_secs=repeat_secs, lang=lang
        )
    except Exception as e:  # noqa: BLE001
        log.error("set_timer loi: %s", e)
        return {"ok": False, "error": "không đặt được việc hẹn giờ"}


def list_timers(user_id: int, limit: int = 20) -> list[dict]:
    res = _get("/agent/timers", {"user_id": int(user_id or 0)})
    if res and isinstance(res.get("timers"), list):
        return res["timers"]
    try:
        A = _local()
        rows = A.list_timers(user_id)
        for r in rows:
            r["run_at_text"] = A.fmt_ts(r.get("run_at"))
        return rows
    except Exception as e:  # noqa: BLE001
        log.error("list_timers loi: %s", e)
        return []


def cancel_timers(user_id: int, which: str | int = "all") -> dict:
    try:
        with httpx.Client(timeout=8) as c:
            r = c.request(
                "DELETE", f"{config.AI_URL}/agent/timers",
                params={"user_id": int(user_id or 0), "which": str(which)}, headers=_headers(),
            )
            if r.status_code == 200:
                data = r.json()
                if isinstance(data, dict):
                    return data
    except Exception as e:  # noqa: BLE001
        log.debug("cancel HTTP loi: %s", e)
    try:
        return _local().cancel_timer(user_id, which)
    except Exception as e:  # noqa: BLE001
        log.error("cancel_timers loi: %s", e)
        return {"ok": False, "error": "không huỷ được"}


# ---------------------------------------------------------------- outbox

def pick_outbox(limit: int = 10) -> list[dict]:
    res = _get("/agent/outbox", {"limit": int(limit)})
    if res and isinstance(res.get("items"), list):
        return res["items"]
    try:
        return _local().claim_outbox(limit)
    except Exception as e:  # noqa: BLE001
        log.debug("pick_outbox loi: %s", e)
        return []


def mark_sent(outbox_id: int) -> None:
    if _post(f"/agent/outbox/{int(outbox_id)}/sent") is not None:
        return
    try:
        _local().outbox_sent(outbox_id)
    except Exception as e:  # noqa: BLE001
        log.debug("mark_sent loi: %s", e)


def mark_fail(outbox_id: int, error: str = "") -> None:
    if _post(f"/agent/outbox/{int(outbox_id)}/fail", params={"error": (error or "")[:300]}) is not None:
        return
    try:
        _local().outbox_fail(outbox_id, error)
    except Exception as e:  # noqa: BLE001
        log.debug("mark_fail loi: %s", e)


def enqueue(chat_id: int, text: str, *, kind: str = "message", caption: str = "",
            user_id: int = 0, file_name: str = "") -> dict:
    body = {
        "chat_id": int(chat_id or 0), "text": text, "kind": kind, "caption": caption,
        "user_id": int(user_id or 0), "file_name": file_name,
    }
    res = _post("/agent/outbox", body)
    if res is not None:
        return res
    try:
        return _local().enqueue(
            chat_id, text, kind=kind, caption=caption, user_id=user_id, file_name=file_name
        )
    except Exception as e:  # noqa: BLE001
        log.error("enqueue loi: %s", e)
        return {"ok": False, "error": "không xếp được tin"}
