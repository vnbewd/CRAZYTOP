# -*- coding: utf-8 -*-
"""toolgate - PHÂN QUYỀN THEO TỪNG TOOL, chặn ngay trong code.

Vì sao cần: model (nhất là 3b) có thể gọi tool ngoài ý muốn, hoặc chủ bot muốn bot
chỉ được đọc dữ liệu chứ không được chạy shell. Prompt không đủ tin cậy — phải chặn
ở tầng code, trước khi `call_tool` được gọi thật.

Ba mức, lưu trong bảng `policies` sẵn có (khoá `tool.<tên>`):
  allow  → chạy bình thường
  ask    → KHÔNG chạy; trả về "cần chủ bot xác nhận" (an toàn cho tool có tác dụng phụ)
  deny   → KHÔNG chạy, không có ngoại lệ

Mặc định: `run_shell` = ask (tool duy nhất có thể đụng máy thật), còn lại = allow.
Chủ bot đổi bằng /tool <tên> <allow|ask|deny> (chỉ owner, xem bot/handlers.py).
"""
from __future__ import annotations

import re

from core import policy

MODES = ("allow", "ask", "deny")

# Tool có tác dụng phụ ra ngoài phạm vi dữ liệu → mặc định phải xin phép.
DEFAULT_MODES: dict[str, str] = {
    "run_shell": "ask",
}

_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{1,40}$")


def mode(name: str) -> str:
    """Mức hiện tại của 1 tool. Giá trị lạ trong DB → về mặc định, không crash."""
    key = (name or "").strip().lower()
    default = DEFAULT_MODES.get(key, "allow")
    raw = (policy.pol(f"tool.{key}", default) or default).strip().lower()
    return raw if raw in MODES else default


def check(name: str) -> dict:
    """Quyết định trước khi chạy tool: {"allowed": bool, "mode": str, "reason": str}."""
    m = mode(name)
    if m == "allow":
        return {"allowed": True, "mode": m, "reason": ""}
    if m == "ask":
        return {
            "allowed": False,
            "mode": m,
            "reason": (
                f"Công cụ '{name}' đang ở mức 'ask': cần chủ bot xác nhận trước khi chạy. "
                f"Chủ bot mở bằng lệnh: /tool {name} allow"
            ),
        }
    return {
        "allowed": False,
        "mode": m,
        "reason": f"Công cụ '{name}' đã bị chặn (deny) bởi chủ bot. Đừng thử lại.",
    }


def set_mode(name: str, new_mode: str) -> dict:
    """Đổi mức của 1 tool. Trả {"ok": bool, "error": str|None, "mode": str}."""
    key = (name or "").strip().lower()
    value = (new_mode or "").strip().lower()
    if not _NAME_RE.match(key):
        return {"ok": False, "error": "tên tool không hợp lệ", "mode": ""}
    if value not in MODES:
        return {"ok": False, "error": "mức phải là allow, ask hoặc deny", "mode": ""}
    res = policy.set_policy(f"tool.{key}", value)
    if not res.get("ok"):
        return {"ok": False, "error": res.get("error") or "không lưu được", "mode": ""}
    return {"ok": True, "error": None, "mode": value}


def reset(name: str) -> dict:
    """Bỏ đặt riêng, quay về mặc định của tool."""
    key = (name or "").strip().lower()
    if not _NAME_RE.match(key):
        return {"ok": False, "error": "tên tool không hợp lệ", "mode": ""}
    try:
        with policy.con() as c:
            c.execute("DELETE FROM policies WHERE key=?", (f"tool.{key}",))
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)[:200], "mode": ""}
    return {"ok": True, "error": None, "mode": mode(key)}


def describe(names: list[str] | None = None) -> list[dict]:
    """Bảng mức của các tool (kèm mặc định) để in cho chủ bot xem."""
    tool_names = [n for n in (names or list(DEFAULT_MODES))]
    for n in DEFAULT_MODES:
        if n not in tool_names:
            tool_names.append(n)
    return [{"name": n, "mode": mode(n), "default": DEFAULT_MODES.get(n, "allow")} for n in tool_names]
