# -*- coding: utf-8 -*-
"""Cầu nối bot ↔ bộ não (FastAPI + Ollama). Mọi lỗi mạng đều được nuốt và trả cờ.

Bot không bao giờ crash vì model chết — chỉ báo "err.ai_offline" cho người dùng.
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


def chat(
    user_id: int,
    text: str,
    lang: str,
    user_name: str = "",
    skill: str | None = None,
    history: list[dict] | None = None,
) -> dict:
    payload = {
        "message": text,
        "lang": lang,
        "user_id": user_id,
        "user_name": user_name or "",
        "history": history or [],
        "skill": skill,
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


def health() -> dict:
    try:
        with httpx.Client(timeout=5) as c:
            r = c.get(f"{config.AI_URL}/health")
            return r.json()
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": str(e)}


def add_memory(user_id: int, text: str, kind: str = "note", tags: str = "") -> bool:
    try:
        with httpx.Client(timeout=20) as c:
            r = c.post(
                f"{config.AI_URL}/memory/add",
                json={"user_id": user_id, "text": text, "kind": kind, "tags": tags},
                headers=_headers(),
            )
            return r.status_code == 200
    except Exception:  # noqa: BLE001
        return False
