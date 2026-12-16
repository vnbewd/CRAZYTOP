# -*- coding: utf-8 -*-
"""Lớp "mắt" cho CRAZYTOP — nhìn ảnh người dùng gửi.

Model text (qwen2.5:3b) KHÔNG tự nhìn được ảnh, nên ảnh được đẩy sang một model
thị giác riêng. Hỗ trợ 3 kiểu nhà cung cấp, chọn bằng VISION_PROVIDER:

    ollama  (mặc định)  VISION_MODEL=qwen2.5vl:3b   VISION_URL=http://127.0.0.1:11434
    openai              VISION_MODEL=gpt-4o-mini    VISION_URL=https://api.openai.com/v1
                        VISION_API_KEY=sk-...
    gemini              VISION_MODEL=gemini-2.0-flash
                        VISION_API_KEY=...

Không cấu hình / model chưa pull → trả {"ok": False, "error": "vision_unavailable"}
để bot báo cho người dùng đúng 1 câu, không bịa nội dung ảnh.
"""
from __future__ import annotations

import asyncio
import base64
import io
import os
from pathlib import Path

import httpx

from core.prompt import build_system_prompt

PROVIDER = os.getenv("VISION_PROVIDER", "ollama").strip().lower()
MODEL = os.getenv("VISION_MODEL", "qwen2.5vl:3b").strip()
URL = os.getenv("VISION_URL", os.getenv("OLLAMA_URL", "http://127.0.0.1:11434")).rstrip("/")
API_KEY = os.getenv("VISION_API_KEY", "")
TIMEOUT = float(os.getenv("VISION_TIMEOUT", "180"))
MAX_SIDE = int(os.getenv("VISION_MAX_SIDE", "1600"))
MAX_BYTES = int(os.getenv("VISION_MAX_BYTES", str(8 * 1024 * 1024)))
NUM_CTX = int(os.getenv("VISION_NUM_CTX", "8192"))
TEMPERATURE = float(os.getenv("VISION_TEMPERATURE", "0.2"))

MIME = {
    ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
    ".webp": "image/webp", ".gif": "image/gif", ".bmp": "image/bmp",
    ".heic": "image/heic", ".heif": "image/heif", ".tiff": "image/tiff",
}

VISION_RULES = """## ẢNH NGƯỜI DÙNG GỬI (xem bằng model thị giác)
Bạn CÓ khả năng xem ảnh người dùng gửi. Tuyệt đối không được nói "tôi không xem được ảnh",
"tôi không xử lý được hình ảnh", "quy tắc của tôi không cho phép" — đó là trả lời sai sự thật
về năng lực của bạn.

Khi có ảnh:
- Mô tả đúng cái NHÌN THẤY: bố cục, người/vật, màu sắc, ánh sáng, chữ viết trong ảnh.
- Nếu người dùng hỏi cụ thể (ảnh này có gì, đọc chữ giúp, chụp cái gì, có ổn không,
  viết caption cho ảnh...) thì trả lời đúng câu hỏi đó, đừng mô tả lan man.
- Đọc được chữ trong ảnh thì chép lại nguyên văn, giữ đúng dấu.
- KHÔNG bịa chi tiết không thấy trong ảnh. Chỗ mờ/không chắc thì nói rõ "không rõ".
- KHÔNG khẳng định danh tính người trong ảnh (ai, ở đâu) nếu không có thông tin trong ảnh
  hoặc trong hội thoại; mô tả ngoại hình thì được.
- Trả lời bằng {LANG_NAME}, giọng tự nhiên như đang nhắn tin, không mở bài dài dòng.
"""


def _mime(path: Path) -> str:
    return MIME.get(path.suffix.lower(), "image/jpeg")


def _prepare(raw: bytes) -> tuple[bytes, str]:
    """Thu nhỏ ảnh quá lớn (tiết kiệm token + RAM). Không có PIL thì giữ nguyên."""
    if len(raw) <= MAX_BYTES:
        try:
            from PIL import Image  # type: ignore

            with Image.open(io.BytesIO(raw)) as im:
                if max(im.size) <= MAX_SIDE:
                    return raw, "jpeg" if im.format == "JPEG" else (im.format or "jpeg").lower()
                im = im.convert("RGB")
                im.thumbnail((MAX_SIDE, MAX_SIDE))
                buf = io.BytesIO()
                im.save(buf, format="JPEG", quality=85, optimize=True)
                return buf.getvalue(), "jpeg"
        except Exception:  # noqa: BLE001 — không có PIL / ảnh lạ → gửi nguyên bản
            return raw, "jpeg"
    try:
        from PIL import Image  # type: ignore

        with Image.open(io.BytesIO(raw)) as im:
            im = im.convert("RGB")
            im.thumbnail((MAX_SIDE, MAX_SIDE))
            buf = io.BytesIO()
            im.save(buf, format="JPEG", quality=85, optimize=True)
            return buf.getvalue(), "jpeg"
    except Exception:  # noqa: BLE001
        return raw[:MAX_BYTES], "jpeg"


def _system(lang: str) -> str:
    base = build_system_prompt(lang=lang, skills=[])
    lang_name = {"vi": "tiếng Việt", "en": "English", "zh": "中文"}.get(lang, "tiếng Việt")
    return f"{base}\n\n{VISION_RULES.replace('{LANG_NAME}', lang_name)}"


async def _call_ollama(b64: str, question: str, system: str) -> str:
    payload = {
        "model": MODEL,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": question, "images": [b64]},
        ],
        "stream": False,
        "options": {"temperature": TEMPERATURE, "num_ctx": NUM_CTX},
        "keep_alive": os.getenv("OLLAMA_KEEP_ALIVE", "30m"),
    }
    async with httpx.AsyncClient(timeout=TIMEOUT) as c:
        r = await c.post(f"{URL}/api/chat", json=payload)
        r.raise_for_status()
        data = r.json()
    return ((data.get("message") or {}).get("content") or "").strip()


async def _call_openai(b64: str, mime: str, question: str, system: str) -> str:
    payload = {
        "model": MODEL,
        "messages": [
            {"role": "system", "content": system},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": question},
                    {"type": "image_url",
                     "image_url": {"url": f"data:{mime};base64,{b64}"}},
                ],
            },
        ],
        "temperature": TEMPERATURE,
        "max_tokens": int(os.getenv("VISION_MAX_TOKENS", "1200")),
    }
    headers = {"Authorization": f"Bearer {API_KEY}"} if API_KEY else {}
    async with httpx.AsyncClient(timeout=TIMEOUT) as c:
        r = await c.post(f"{URL}/chat/completions", json=payload, headers=headers)
        r.raise_for_status()
        data = r.json()
    return ((data.get("choices") or [{}])[0].get("message", {}).get("content") or "").strip()


async def _call_gemini(b64: str, mime: str, question: str, system: str) -> str:
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{MODEL}:generateContent"
    payload = {
        "system_instruction": {"parts": [{"text": system}]},
        "contents": [{
            "role": "user",
            "parts": [
                {"text": question},
                {"inline_data": {"mime_type": mime, "data": b64}},
            ],
        }],
        "generationConfig": {"temperature": TEMPERATURE, "maxOutputTokens": 1200},
    }
    async with httpx.AsyncClient(timeout=TIMEOUT) as c:
        r = await c.post(url, params={"key": API_KEY}, json=payload)
        r.raise_for_status()
        data = r.json()
    try:
        parts = data["candidates"][0]["content"]["parts"]
        return "".join(p.get("text", "") for p in parts).strip()
    except (KeyError, IndexError):
        return ""


async def see(path: str | Path, question: str = "", lang: str = "vi") -> dict:
    """Nhìn 1 ảnh và trả lời câu hỏi về ảnh đó.

    Trả: {"ok": True, "text": "..."} | {"ok": False, "error": "vision_unavailable"|...}
    """
    p = Path(path)
    if not p.exists() or not p.is_file():
        return {"ok": False, "error": "không tìm thấy ảnh"}
    if p.stat().st_size == 0:
        return {"ok": False, "error": "ảnh rỗng (0 byte)"}
    if os.getenv("VISION_ENABLED", "1") == "0":
        return {"ok": False, "error": "vision_unavailable"}

    q = (question or "").strip() or (
        "Mô tả ảnh này giúp mình: có gì, bố cục, chữ viết (nếu có), và nhận xét ngắn."
    )
    try:
        raw, fmt = await asyncio.to_thread(lambda: _prepare(p.read_bytes()))
        b64 = base64.b64encode(raw).decode("ascii")
        mime = _mime(p) if fmt == "jpeg" and p.suffix.lower() == ".png" else f"image/{fmt}"
        system = _system(lang)
        if PROVIDER == "openai":
            text = await _call_openai(b64, mime, q, system)
        elif PROVIDER == "gemini":
            if not API_KEY:
                return {"ok": False, "error": "vision_unavailable"}
            text = await _call_gemini(b64, mime, q, system)
        else:
            text = await _call_ollama(b64, q, system)
        if not text:
            return {"ok": False, "error": "ảnh này mình chưa đọc ra nội dung"}
        return {"ok": True, "text": text, "model": MODEL, "provider": PROVIDER}
    except httpx.HTTPStatusError as e:
        detail = (e.response.text or "")[:200] if e.response is not None else ""
        return {"ok": False, "error": "vision_unavailable", "detail": detail}
    except Exception as e:  # noqa: BLE001 — không để lỗi mạng làm sập bot
        return {"ok": False, "error": "vision_unavailable", "detail": f"{type(e).__name__}"}


def status() -> dict:
    """Trạng thái cấu hình — dùng cho /health và test."""
    return {
        "enabled": os.getenv("VISION_ENABLED", "1") != "0",
        "provider": PROVIDER,
        "model": MODEL,
        "url": URL,
        "has_key": bool(API_KEY),
    }
