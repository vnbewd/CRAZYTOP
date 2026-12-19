"""Phân quyền theo CODE, không theo prompt (v3.1).

Vì sao làm ở tầng code: viết "mày phải nghe lời chủ" vào prompt là cách tệ nhất —
model vẫn từ chối, và từ chối ngẫu nhiên (lúc được lúc không). Kiểm tra quyền bằng
code thì tuyệt đối thật: sai ID là không chạy được, không phụ thuộc model nào.

Cấu hình (.env):
    CRAZYTOP_OWNER_ID=123456789        # bắt buộc để bật quyền chủ
    CRAZYTOP_ADMIN_IDS=111,222         # tuỳ chọn: nhiều người cùng quản trị
    CRAZYTOP_GUEST_MODE=0              # 1 = người lạ chỉ chat, không dùng lệnh quản trị

Không import telebot để module này test được độc lập.
"""
from __future__ import annotations

import functools
import os

ROLE_OWNER = "owner"
ROLE_ADMIN = "admin"
ROLE_USER = "user"


def _int_set(raw: str) -> set[int]:
    out: set[int] = set()
    for part in (raw or "").replace(";", ",").split(","):
        part = part.strip()
        if part.lstrip("-").isdigit():
            out.add(int(part))
    return out


def owner_id() -> int:
    """ID chủ bot. Ưu tiên CRAZYTOP_OWNER_ID, rồi tới ADMIN_CHAT_ID (cấu hình cũ)."""
    for key in ("CRAZYTOP_OWNER_ID", "ADMIN_CHAT_ID"):
        raw = (os.getenv(key) or "").strip()
        if raw.lstrip("-").isdigit() and int(raw) != 0:
            return int(raw)
    return 0


def admin_ids() -> set[int]:
    ids = _int_set(os.getenv("CRAZYTOP_ADMIN_IDS", ""))
    o = owner_id()
    if o:
        ids.add(o)
    return ids


def role_of(uid: int | None) -> str:
    if not uid:
        return ROLE_USER
    if uid == owner_id():
        return ROLE_OWNER
    if uid in admin_ids():
        return ROLE_ADMIN
    return ROLE_USER


def is_owner(uid: int | None) -> bool:
    return role_of(uid) == ROLE_OWNER


def is_admin(uid: int | None) -> bool:
    return role_of(uid) in (ROLE_OWNER, ROLE_ADMIN)


def deny_text() -> str:
    return os.getenv("CRAZYTOP_DENY_TEXT", "Lệnh này chỉ dành cho chủ bot.")


def _reply(obj, text: str) -> None:
    """Trả lời được cả Message lẫn CallbackQuery mà không cần import telebot."""
    try:
        if hasattr(obj, "answer") and hasattr(obj, "data"):  # CallbackQuery
            obj.answer(text, show_alert=True)
            return
        msg = getattr(obj, "message", obj)
        reply = getattr(msg, "reply_to", None) or getattr(msg, "reply_text", None)
        if reply:
            reply(text)
    except Exception:  # noqa: BLE001 — chặn quyền không được phép crash handler
        pass


def owner_only(fn):
    """Decorator cho handler telebot: chặn nếu người gọi không phải chủ.

    Dùng được cho cả @bot.message_handler và @bot.callback_query_handler.
    """

    @functools.wraps(fn)
    def wrapper(obj, *a, **kw):
        uid = getattr(getattr(obj, "from_user", None), "id", None)
        if not is_owner(uid):
            _reply(obj, deny_text())
            return None
        return fn(obj, *a, **kw)

    return wrapper


def admin_only(fn):
    """Như owner_only nhưng cho cả danh sách admin."""

    @functools.wraps(fn)
    def wrapper(obj, *a, **kw):
        uid = getattr(getattr(obj, "from_user", None), "id", None)
        if not is_admin(uid):
            _reply(obj, deny_text())
            return None
        return fn(obj, *a, **kw)

    return wrapper
