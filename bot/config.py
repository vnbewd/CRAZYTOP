# -*- coding: utf-8 -*-
"""Cấu hình bot — MỌI con số ở đây do bạn quyết. Đừng copy số của bot khác.

Đọc từ .env (không cần thư viện ngoài). Sửa xong restart service là áp dụng.
"""
from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _env(key: str, default: str = "") -> str:
    # .env có dòng rỗng kiểu "BOT_DB=" thì coi như KHÔNG đặt, dùng mặc định.
    # (nếu không, Path("") = "." và sqlite3 báo "unable to open database file")
    return os.getenv(key) or default


def _int(key: str, default: int) -> int:
    try:
        return int(os.getenv(key, str(default)))
    except ValueError:
        return default


def _float(key: str, default: float) -> float:
    try:
        return float(os.getenv(key, str(default)))
    except ValueError:
        return default


# ---------- Telegram ----------
BOT_TOKEN = _env("BOT_TOKEN")
BOT_USERNAME = _env("BOT_USERNAME", "")          # chỉ để hiển thị, không bắt buộc
ADMIN_CHAT_ID = _int("ADMIN_CHAT_ID", 0)          # nhận feedback + yêu cầu nạp
ADMIN_USERNAME = _env("ADMIN_USERNAME", "")       # không dấu @, để tạo link liên hệ

# ---------- Bộ não (API server) ----------
AI_URL = _env("AI_URL", "http://127.0.0.1:8100")
AI_TOKEN = _env("CRAZYTOP_TOKEN", "")
AI_TIMEOUT = _int("AI_TIMEOUT", 300)

# ---------- Điểm & luật chơi ----------
COST_PER_MESSAGE = _int("COST_PER_MESSAGE", 1)          # trừ mỗi lượt gọi AI
SIGNUP_BONUS = _int("SIGNUP_BONUS", 10)                 # điểm cho người mới
INVITE_REWARD_POINTS = _int("INVITE_REWARD_POINTS", 20)
INVITE_VALID_MIN_MESSAGES = _int("INVITE_VALID_MIN_MESSAGES", 3)   # bạn định nghĩa "dùng thật"
INVITE_GOAL = _int("INVITE_GOAL", 10)
DAILY_GIFT_POINTS = _int("DAILY_GIFT_POINTS", 2)
TIMEZONE = _env("TIMEZONE", "Asia/Ho_Chi_Minh")

TOPUP_PACKAGES = [
    {"id": "p1", "amount": _env("PKG1_AMOUNT", "50k"), "points": _int("PKG1_POINTS", 500)},
    {"id": "p2", "amount": _env("PKG2_AMOUNT", "100k"), "points": _int("PKG2_POINTS", 1000)},
    {"id": "p3", "amount": _env("PKG3_AMOUNT", "200k"), "points": _int("PKG3_POINTS", 2000)},
]

# ---------- Trả lời kiểu "chảy" (hiện chữ ngay, không bắt user đợi) ----------
STREAM_ENABLED = _int("STREAM_ENABLED", 1)               # 0 = tắt, quay về trả 1 cục như cũ
STREAM_FIRST_CHARS = _int("STREAM_FIRST_CHARS", 80)       # ~30% khối đầu: đủ 80 ký tự là gửi luôn
STREAM_FIRST_WAIT = _float("STREAM_FIRST_WAIT", 2.0)      # quá 2s chưa đủ chữ → hiện luôn phần đang có
STREAM_PRIME_DELAY = _float("STREAM_PRIME_DELAY", 2.5)    # model im quá 2.5s → hiện "đang nghĩ" (0 = tắt)
STREAM_EDIT_INTERVAL = _float("STREAM_EDIT_INTERVAL", 1.2)  # giãn cách sửa tin (Telegram chặn sửa quá nhanh)
STREAM_EDIT_MIN_DELTA = _int("STREAM_EDIT_MIN_DELTA", 40)   # thêm ≥40 ký tự mới sửa lại tin
STREAM_CHUNK = _int("STREAM_CHUNK", 3600)                  # trần ký tự mỗi tin khi câu trả lời dài
STREAM_MARKDOWN = _int("STREAM_MARKDOWN", 0)               # 0 = gửi chữ thường (markdown dở dang dễ vỡ)

# ---------- Chống spam ----------
RATE_LIMIT_SECONDS = _int("RATE_LIMIT_SECONDS", 6)     # 1 user / 6s (tránh nghẽn Ollama)
GROUP_SPAM_LIMIT = _int("GROUP_SPAM_LIMIT", 6)         # 6 tin
GROUP_SPAM_WINDOW = _int("GROUP_SPAM_WINDOW", 10)      # trong 10 giây
STATE_TIMEOUT = _int("STATE_TIMEOUT", 600)             # 10 phút thì bỏ trạng thái chờ

# ---------- DB ----------
DB_PATH = Path(_env("BOT_DB", str(ROOT / "data" / "bot.sqlite3")))
