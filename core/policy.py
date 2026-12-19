"""Chính sách dữ liệu cá nhân (v3.1) — chủ bot quyết, code thi hành.

Mục đích: /teach lưu thông tin người khác (họ tên, ngày sinh, CCCD, SĐT...). Những
thứ đó là dữ liệu cá nhân, nên phải có công tắc rõ ràng thay vì rải if khắp handler:

  - Trường nào được phép lưu  → privacy.<field> = allow | deny
  - Trường nào được phép hiện → display.mask = 1 (mặc định: luôn che bớt)
  - Trần số trường 1 lần dạy  → teach.max_fields

Chủ bot đổi bằng /policy <key> <value>, có hiệu lực NGAY (không cần restart) vì
mỗi lần đọc đều query DB, không cache trong RAM.

File này chỉ dùng stdlib để test độc lập được, không import bot/*.
"""
from __future__ import annotations

import os
import sqlite3
from pathlib import Path

_HERE = Path(__file__).resolve().parent
ROOT = _HERE.parent

_SCHEMA = """
CREATE TABLE IF NOT EXISTS policies (
    key     TEXT PRIMARY KEY,
    value   TEXT,
    updated TEXT DEFAULT (datetime('now'))
);
"""

# Mặc định coi như "chưa ai đặt gì". Đây cũng là giá trị dùng khi DB chưa có bảng.
DEFAULTS: dict[str, str] = {
    # Thông tin cá nhân được phép lưu
    "privacy.full_name": "allow",
    "privacy.dob": "allow",
    "privacy.cccd": "allow",
    "privacy.phone": "allow",
    "privacy.address": "deny",
    "privacy.note": "allow",
    # Hiển thị: 1 = che bớt khi in ra chat (không bao giờ in full CCCD/SĐT)
    "display.mask": "1",
    # /teach tối đa bao nhiêu trường một lần
    "teach.max_fields": "8",
    # 1 = bắt xác nhận trước khi ghi; 0 = ghi luôn
    "teach.require_confirm": "1",
    # Số ngày giữ dữ liệu (0 = giữ tới khi xoá tay)
    "teach.retention_days": "0",
}

ALLOWED_VALUES = {"allow", "deny"}


def db_path() -> Path:
    raw = os.getenv("POLICY_DB") or os.getenv("BOT_DB") or ""
    if raw:
        return Path(raw)
    return ROOT / "data" / "bot.sqlite3"


def con() -> sqlite3.Connection:
    p = db_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(p, timeout=5)
    c.executescript(_SCHEMA)
    return c


def all_policies() -> dict[str, str]:
    """Mặc định + giá trị đã lưu (giá trị lưu thắng)."""
    out = dict(DEFAULTS)
    try:
        with con() as c:
            for k, v in c.execute("SELECT key, value FROM policies").fetchall():
                if v is not None:
                    out[str(k)] = str(v)
    except sqlite3.Error:
        pass
    return out


def pol(key: str, default: str = "deny") -> str:
    """Đọc 1 chính sách. Không có trong DB lẫn DEFAULTS → default truyền vào."""
    try:
        with con() as c:
            row = c.execute("SELECT value FROM policies WHERE key=?", (key,)).fetchone()
        if row and row[0] is not None:
            return str(row[0])
    except sqlite3.Error:
        pass
    return DEFAULTS.get(key, default)


def pol_bool(key: str, default: bool = False) -> bool:
    v = pol(key, "1" if default else "0").strip().lower()
    return v in ("1", "true", "yes", "on", "allow")


def pol_int(key: str, default: int = 0) -> int:
    v = pol(key, str(default)).strip()
    return int(v) if v.lstrip("-").isdigit() else default


def set_policy(key: str, value: str) -> dict:
    """Đặt chính sách. Trả {"ok": bool, "error": str|None} — handler quyết định in gì."""
    key = (key or "").strip()
    value = (value or "").strip().lower()
    if not key:
        return {"ok": False, "error": "thiếu tên chính sách"}
    if key.startswith("privacy.") and value not in ALLOWED_VALUES:
        return {"ok": False, "error": "privacy.* chỉ nhận allow hoặc deny"}
    if key in ("display.mask",) and value not in ("0", "1"):
        return {"ok": False, "error": f"{key} chỉ nhận 0 hoặc 1"}
    try:
        with con() as c:
            c.execute(
                "INSERT INTO policies(key, value, updated) VALUES (?,?,datetime('now')) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated=datetime('now')",
                (key, value),
            )
        return {"ok": True, "key": key, "value": value}
    except sqlite3.Error as e:
        return {"ok": False, "error": f"lỗi DB: {e}"}


def reset_policy(key: str) -> dict:
    try:
        with con() as c:
            c.execute("DELETE FROM policies WHERE key=?", ((key or "").strip(),))
        return {"ok": True}
    except sqlite3.Error as e:
        return {"ok": False, "error": str(e)}


# ---------------------------------------------------------------- fields

FIELD_LABELS = {
    "full_name": "Họ tên",
    "dob": "Ngày sinh",
    "cccd": "CCCD",
    "phone": "SĐT",
    "address": "Địa chỉ",
    "note": "Ghi chú",
}


def field_allowed(field: str) -> bool:
    return pol(f"privacy.{field}", "deny") == "allow"


def allowed_fields(fields: list[str]) -> list[str]:
    return [f for f in fields if field_allowed(f)]


def mask_value(field: str, value: str) -> str:
    """Che bớt khi in ra. display.mask=0 thì in nguyên (chủ bot tự chịu)."""
    v = "" if value is None else str(value)
    if not v:
        return ""
    if pol("display.mask", "1") != "1":
        return v
    if field == "cccd":
        return v[:3] + "*" * max(0, len(v) - 6) + v[-3:] if len(v) > 6 else "*" * len(v)
    if field == "phone":
        return v[:3] + "*" * max(0, len(v) - 5) + v[-2:] if len(v) > 5 else "*" * len(v)
    if field == "dob":
        # 12/03/1990 → **/03/1990 (giấu ngày, giữ tháng/năm)
        parts = v.replace("-", "/").split("/")
        if len(parts) == 3:
            return f"**/{parts[1]}/{parts[2]}"
        return v
    if field == "full_name":
        words = v.split()
        if len(words) <= 1:
            return v[:1] + "*" * max(0, len(v) - 1)
        return words[0] + " " + "".join(w[:1] + "*" * max(0, len(w) - 1) for w in words[1:])
    if field == "address":
        return v[:8] + "..." if len(v) > 8 else v
    return v


def mask_row(row: dict) -> dict:
    """Che toàn bộ 1 bản ghi người (dict field → value) để in ra chat."""
    return {k: mask_value(k, v) for k, v in row.items()}
