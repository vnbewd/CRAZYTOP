# -*- coding: utf-8 -*-
"""Cầu nối bot ↔ bộ não (FastAPI + Ollama). Mọi lỗi mạng đều được nuốt và trả cờ.

Bot không bao giờ crash vì model chết — chỉ báo "err.ai_offline" cho người dùng.
"""
from __future__ import annotations

import json
import logging

import httpx

from . import config

log = logging.getLogger(__name__)


def _headers() -> dict:
    h = {"Content-Type": "application/json"}
    if config.AI_TOKEN:
        h["Authorization"] = f"Bearer {config.AI_TOKEN}"
    return h


def chat(
    user_id: int,
    text: str,
    lang: str,
    user_name: str = "",
    skill: str | None = None,
    history: list[dict] | None = None,
    mode: str = "chat",
    context: str = "",
    chat_id: int = 0,
) -> dict:
    payload = {
        "message": text,
        "lang": lang,
        "user_id": user_id,
        "chat_id": chat_id,
        "user_name": user_name or "",
        "history": history or [],
        "skill": skill,
        "mode": mode,
        "context": context or "",
    }
    try:
        with httpx.Client(timeout=config.AI_TIMEOUT) as c:
            r = c.post(f"{config.AI_URL}/chat", json=payload, headers=_headers())
            r.raise_for_status()
            data = r.json()
            return {
                "ok": True,
                "answer": data.get("answer", "").strip(),
                "model": data.get("model", ""),
                "skills": data.get("skills", []),
                "trace": data.get("trace", []),
            }
    except httpx.HTTPStatusError as e:
        log.error("AI HTTP %s: %s", e.response.status_code, e.response.text[:200])
        return {"ok": False, "error": "http", "answer": ""}
    except Exception as e:  # noqa: BLE001
        log.error("AI lỗi: %s", e)
        return {"ok": False, "error": str(e), "answer": ""}


def chat_stream(
    user_id: int,
    text: str,
    lang: str,
    user_name: str = "",
    skill: str | None = None,
    history: list[dict] | None = None,
    chat_id: int = 0,
):
    """Như chat() nhưng nhả dần từng sự kiện để bot hiện chữ ngay khi model đang viết.

    Sự kiện: start / delta / reset / tool / done / error.
    Lỗi mạng → nhả 1 sự kiện error rồi dừng (handler tự quay về chat() nếu chưa hiện gì).
    """
    payload = {
        "message": text,
        "lang": lang,
        "user_id": user_id,
        "chat_id": chat_id,
        "user_name": user_name or "",
        "history": history or [],
        "skill": skill,
    }
    got = 0
    try:
        timeout = httpx.Timeout(config.AI_TIMEOUT, connect=5.0)
        with httpx.Client(timeout=timeout) as c:
            with c.stream(
                "POST", f"{config.AI_URL}/chat/stream", json=payload, headers=_headers()
            ) as r:
                if r.status_code != 200:
                    try:
                        r.read()
                    except Exception:  # noqa: BLE001
                        pass
                    yield {"type": "error", "error": f"http {r.status_code}"}
                    return
                for line in r.iter_lines():
                    line = (line or "").strip()
                    if not line:
                        continue
                    try:
                        ev = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if not isinstance(ev, dict):
                        continue
                    got += 1
                    yield ev
        if got == 0:
            yield {"type": "error", "error": "empty stream"}
    except Exception as e:  # noqa: BLE001
        log.error("AI stream lỗi: %s", e)
        yield {"type": "error", "error": str(e)}


def health() -> dict:
    try:
        with httpx.Client(timeout=5) as c:
            r = c.get(f"{config.AI_URL}/health")
            return r.json()
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": str(e)}


