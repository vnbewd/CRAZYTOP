from __future__ import annotations

import re
import time
from typing import Any

_SESSIONS: dict[int, dict[str, Any]] = {}
_TTL_SECONDS = 3600
_MAX_SESSIONS = 200

_NEXT_RE = re.compile(
    r"^\s*(tiếp|đọc tiếp|phần tiếp|next|continue|tiếp tục)\s*[.!?]*\s*$",
    re.IGNORECASE,
)
_PART_RE = re.compile(
    r"^\s*(?:phần|part|đoạn)\s*(\d{1,3})\s*(?:đi|nhé|nha|[.!?])*\s*$",
    re.IGNORECASE,
)


def _cleanup() -> None:
    now = time.time()
    expired = [uid for uid, s in _SESSIONS.items() if now - s.get("updated_at", 0) > _TTL_SECONDS]
    for uid in expired:
        _SESSIONS.pop(uid, None)
    if len(_SESSIONS) > _MAX_SESSIONS:
        oldest = sorted(_SESSIONS.items(), key=lambda kv: kv[1].get("updated_at", 0))
        for uid, _ in oldest[: len(_SESSIONS) - _MAX_SESSIONS]:
            _SESSIONS.pop(uid, None)


def split_into_parts(text: str) -> list[str]:
    """Chia văn bản thành các phần nhỏ; nếu nặng (>10000 ký tự) chia ~1/10 mỗi phần."""
    body = (text or "").strip()
    if not body:
        return []

    n = len(body)
    if n <= 4500:
        return [body]

    if n > 10000:
        target_parts = 10
        chunk_size = max(1500, min(4200, (n + target_parts - 1) // target_parts))
    else:
        chunk_size = 2500

    parts: list[str] = []
    start = 0
    while start < n and len(parts) < 25:
        end = min(n, start + chunk_size)
        if end < n:
            # Ưu tiên ngắt ở xuống dòng hoặc dấu câu gần cuối khối
            cut = body.rfind("\n", start + int(chunk_size * 0.6), end)
            if cut == -1:
                cut = body.rfind(". ", start + int(chunk_size * 0.6), end)
            if cut != -1 and cut > start:
                end = cut + 1
        seg = body[start:end].strip()
        if seg:
            parts.append(seg)
        start = end
    return parts or [body]


def save_session(
    user_id: int,
    title: str,
    text: str,
    question: str = "",
    lang: str = "vi",
) -> dict[str, Any]:
    """Lưu tài liệu/nội dung để đọc từng phần cho user_id."""
    _cleanup()
    parts = split_into_parts(text)
    session = {
        "title": title or "Tài liệu",
        "parts": parts,
        "current_index": 0,  # 0-based (phần 1)
        "question": question or "",
        "lang": lang if lang in ("vi", "en", "zh") else "vi",
        "updated_at": time.time(),
    }
    if user_id:
        _SESSIONS[user_id] = session
    return session


def get_session(user_id: int) -> dict[str, Any] | None:
    _cleanup()
    if not user_id:
        return None
    s = _SESSIONS.get(user_id)
    if not s:
        return None
    s["updated_at"] = time.time()
    return s


def parse_continuation_request(message: str) -> tuple[str, int | None]:
    """Nhận diện tin nhắn yêu cầu đọc tiếp hoặc nhảy tới phần N.
    Trả về ("next", None) | ("goto", part_num_1_based) | ("none", None).
    """
    msg = (message or "").strip()
    if not msg:
        return ("none", None)
    if _NEXT_RE.match(msg):
        return ("next", None)
    m = _PART_RE.match(msg)
    if m:
        return ("goto", int(m.group(1)))
    return ("none", None)


def format_footer(index_0: int, total: int, lang: str = "vi") -> str:
    cur = index_0 + 1
    rem = max(0, total - cur)
    if lang == "en":
        if rem == 0:
            return f"\n\n---\nPart {cur}/{total} (completed)."
        return f"\n\n---\nPart {cur}/{total} ({rem} left). Reply \"next\" or \"part {cur + 1}\" to continue."
    if lang == "zh":
        if rem == 0:
            return f"\n\n---\n第 {cur}/{total} 部分（已读完）。"
        return f"\n\n---\n第 {cur}/{total} 部分（还剩 {rem} 部分）。回复“继续”或“第 {cur + 1} 部分”继续阅读。"
    if rem == 0:
        return f"\n\n---\nĐang đọc phần {cur}/{total} (đã hết)."
    return f"\n\n---\nĐang đọc phần {cur}/{total} (còn {rem} phần). Gõ \"tiếp\" hoặc \"phần {cur + 1}\" để đọc tiếp."
