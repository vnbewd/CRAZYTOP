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


def vision(path: str, question: str, lang: str, user_id: int = 0, user_name: str = "") -> dict:
    """Nhìn ảnh (đường dẫn tương đối trong WORKDIR) và trả lời câu hỏi về ảnh."""
    payload = {
        "path": path,
        "question": question or "",
        "lang": lang,
        "user_id": user_id,
        "user_name": user_name or "",
    }
    try:
        with httpx.Client(timeout=config.FILE_TIMEOUT) as c:
            r = c.post(f"{config.AI_URL}/vision", json=payload, headers=_headers())
            r.raise_for_status()
            data = r.json()
            if not data.get("ok"):
                return {"ok": False, "error": data.get("error") or "vision_unavailable", "answer": ""}
            return {"ok": True, "answer": (data.get("answer") or "").strip()}
    except httpx.HTTPStatusError as e:
        log.error("vision HTTP %s: %s", e.response.status_code, e.response.text[:200])
        return {"ok": False, "error": "vision_unavailable", "answer": ""}
    except Exception as e:  # noqa: BLE001
        log.error("vision lỗi: %s", e)
        return {"ok": False, "error": "vision_unavailable", "answer": ""}


def read_file(path: str, question: str, lang: str, user_id: int = 0, user_name: str = "") -> dict:
    """Đọc file người dùng gửi (nén / docx / pdf / text / ảnh) và trả lời về nội dung."""
    payload = {
        "path": path,
        "question": question or "",
        "lang": lang,
        "user_id": user_id,
        "user_name": user_name or "",
    }
    try:
        with httpx.Client(timeout=config.FILE_TIMEOUT) as c:
            r = c.post(f"{config.AI_URL}/file", json=payload, headers=_headers())
            r.raise_for_status()
            data = r.json()
            if not data.get("ok"):
                return {
                    "ok": False,
                    "error": data.get("error") or "read_failed",
                    "answer": "",
                    "kind": data.get("kind"),
                }
            return {
                "ok": True,
                "answer": (data.get("answer") or "").strip(),
                "kind": data.get("kind"),
                "count": data.get("count"),
                "entries": data.get("entries") or [],
                "truncated": bool(data.get("truncated")),
            }
    except httpx.HTTPStatusError as e:
        log.error("file HTTP %s: %s", e.response.status_code, e.response.text[:200])
        return {"ok": False, "error": "read_failed", "answer": ""}
    except Exception as e:  # noqa: BLE001
        log.error("file lỗi: %s", e)
        return {"ok": False, "error": "read_failed", "answer": ""}


def link(text: str, lang: str, user_id: int = 0, user_name: str = "") -> dict:
    """Đọc link GitHub / Google Drive dán trong tin nhắn (server tự tải và trích nội dung)."""
    payload = {
        "text": text,
        "lang": lang,
        "user_id": user_id,
        "user_name": user_name or "",
    }
    try:
        with httpx.Client(timeout=config.FILE_TIMEOUT) as c:
            r = c.post(f"{config.AI_URL}/link", json=payload, headers=_headers())
            r.raise_for_status()
            data = r.json()
            if not data.get("ok"):
                return {"ok": False, "error": data.get("error") or "link_read_failed",
                        "answer": "", "sources": data.get("sources") or []}
            return {
                "ok": True,
                "answer": (data.get("answer") or "").strip(),
                "sources": data.get("sources") or [],
                "errors": data.get("errors") or [],
                "chars": data.get("chars") or 0,
            }
    except httpx.HTTPStatusError as e:
        log.error("link HTTP %s: %s", e.response.status_code, e.response.text[:200])
        return {"ok": False, "error": "link_read_failed", "answer": ""}
    except Exception as e:  # noqa: BLE001
        log.error("link lỗi: %s", e)
        return {"ok": False, "error": "link_read_failed", "answer": ""}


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
