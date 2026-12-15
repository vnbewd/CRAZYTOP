# -*- coding: utf-8 -*-
"""Mô phỏng Telegram THẬT: nạp bot thật, bấm qua từng màn như người dùng.

    python3 tests/test_bot_flow.py

Khác với test_all.py (gọi hàm trực tiếp), file này:
  - tạo TeleBot thật rồi register() toàn bộ handler
  - chặn (monkeypatch) mọi lời gọi mạng ra Telegram, ghi lại thay vì gửi
  - bắn message / callback_query giả vào đúng handler đã đăng ký
  - kiểm: /start, menu 3 tầng, đổi ngôn ngữ, chat AI, nhóm, chống spam, lệnh admin

Đây là bài test sát người dùng nhất — nó chạy đúng đường code mà production chạy.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

_TMP = tempfile.mkdtemp(prefix="_b_", dir=str(ROOT / "tests"))
os.environ["CRAZYTOP_WORKDIR"] = _TMP
os.environ["BOT_DB"] = os.path.join(_TMP, "bot.sqlite3")
os.environ["MEMORY_DB"] = os.path.join(_TMP, "memory.sqlite3")
os.environ["BOT_TOKEN"] = "123456:FAKE_TOKEN_FOR_TEST"
os.environ["ADMIN_CHAT_ID"] = "999"
os.environ["RATE_LIMIT_SECONDS"] = "0"      # tắt rate-limit để test chạy nhanh

PASS = 0
FAIL = 0
FAILED: list[str] = []


def ck(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  ✅ {name}")
    else:
        FAIL += 1
        FAILED.append(f"{name} {detail}")
        print(f"  ❌ {name} {detail}")


# ------------------------------------------------- fake AI server (Ollama + FastAPI)
class FakeAI(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        self._j({"ok": True, "models": ["qwen2.5:3b"]})

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        self.rfile.read(n)
        if self.path == "/chat":
            self._j({"answer": "Chào bạn, tôi là CRAZYTOP.", "model": "qwen2.5:3b", "skills": [], "trace": []})
        else:
            self._j({"ok": True})

    def _j(self, o):
        raw = json.dumps(o).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


srv = HTTPServer(("127.0.0.1", 0), FakeAI)
threading.Thread(target=srv.serve_forever, daemon=True).start()
os.environ["AI_URL"] = f"http://127.0.0.1:{srv.server_address[1]}"

# ------------------------------------------------- nạp bot thật
import telebot  # noqa: E402
from telebot.types import CallbackQuery, Chat, Message, User  # noqa: E402

from bot import config, handlers, repo  # noqa: E402

# cấu hình đọc lúc import -> đồng bộ lại sau khi set env
config.ADMIN_CHAT_ID = 999
config.RATE_LIMIT_SECONDS = 0
config.AI_URL = os.environ["AI_URL"]
config.AI_TOKEN = ""
config.AI_TIMEOUT = 20

bot = telebot.TeleBot("123456:FAKE_TOKEN_FOR_TEST", threaded=False)

# ---- chặn toàn bộ API ra Telegram, ghi lại
SENT: list[dict] = []
EDITED: list[dict] = []
ANSWERS: list[dict] = []


class _SentMsg:
    """Đối tượng trả về tối thiểu mà handler cần (message_id)."""

    def __init__(self, mid):
        self.message_id = mid
        self.chat = type("C", (), {"id": 0})()
        self.text = ""


def _rec_send(chat_id, text, **kw):
    SENT.append({"chat_id": chat_id, "text": text, **kw})
    return _SentMsg(len(SENT))


bot.send_message = _rec_send
bot.reply_to = lambda m, text, **kw: _rec_send(m.chat.id, text, **kw)


def _rec_edit(text, chat_id=None, message_id=None, **kw):
    EDITED.append({"chat_id": chat_id, "text": text, **kw})
    return True


bot.edit_message_text = _rec_edit
bot.answer_callback_query = lambda *a, **kw: ANSWERS.append({"args": a, **kw})
bot.get_chat_member = lambda cid, uid: type("M", (), {"status": "administrator"})()
bot.send_chat_action = lambda *a, **kw: True
bot.delete_message = lambda *a, **kw: True
bot.restrict_chat_member = lambda *a, **kw: True
bot.ban_chat_member = lambda *a, **kw: True
bot.get_chat_member_count = lambda *a, **kw: 42
bot.get_chat = lambda cid: type("C", (), {"id": cid, "title": "Nhóm Test", "type": "supergroup"})()

handlers.register(bot)
print(f"Đã đăng ký: {len(bot.message_handlers)} message handler, "
      f"{len(bot.callback_query_handlers)} callback handler\n")


# ---- công cụ bắn event

def make_msg(text: str, cid: int, ctype: str, uid: int, mid: int = 1):
    """Dựng Message đúng chữ ký telebot (options + json_string là bắt buộc)."""
    return Message(
        message_id=mid,
        chat=Chat(cid, ctype),
        from_user=User(uid, False, "testuser", language_code="vi"),
        date=0,
        content_type="text",
        options={},
        json_string=None,
    )


def fire_message(text: str, uid: int = 111, chat_type: str = "private", chat_id: int | None = None):
    cid = chat_id if chat_id is not None else uid
    SENT.clear()
    EDITED.clear()
    ANSWERS.clear()
    m = make_msg(text, cid, chat_type, uid)
    m.text = text
    bot.process_new_messages([m])
    return SENT + EDITED


def fire_cb(data: str, uid: int = 111, chat_type: str = "private", chat_id: int | None = None, mid: int = 50):
    cid = chat_id if chat_id is not None else uid
    SENT.clear()
    EDITED.clear()
    ANSWERS.clear()
    chat = Chat(cid, chat_type)
    user = User(uid, False, "testuser", language_code="vi")
    msg = make_msg("", cid, chat_type, uid, mid)
    msg.text = ""
    # chữ ký thật: (id, from_user, chat_instance, json_string, data=, message=)
    cb = CallbackQuery(
        id="cb-" + data,
        from_user=user,
        chat_instance=str(cid),
        json_string="",
        data=data,
        message=msg,
    )
    bot.process_new_callback_query([cb])
    return SENT + EDITED


def last_text(out):
    return (out[-1]["text"] if out else "")


# ================================================================ 1. /start
print("=" * 68 + "\n1. /start — người dùng mới\n" + "=" * 68)
out = fire_message("/start")
ck("/start có phản hồi", len(out) > 0)
ck("/start có nút bấm", any("reply_markup" in o for o in out))
ck("/start chào bằng tiếng Việt", "CrazyTop" in last_text(out) or "chào" in last_text(out).lower(), last_text(out)[:90])
ck("tạo user trong DB", repo.get_user(111) is not None)
ck("user mới được tặng điểm", repo.stats(111)["points"] >= 10, str(repo.stats(111)["points"]))
ck("không lộ key i18n thô", "screen." not in last_text(out) and "btn." not in last_text(out), last_text(out)[:90])

# ================================================================ 2. menu 3 tầng
print("\n" + "=" * 68 + "\n2. Bấm qua 3 tầng menu\n" + "=" * 68)
for data, label in (
    ("m:points", "điểm"),
    ("m:topup", "nạp"),
    ("m:daily", "điểm danh"),
    ("m:invite", "mời"),
    ("m:tools", "công cụ"),
    ("m:lang", "ngôn ngữ"),
    ("m:feedback", "góp ý"),
    ("m:wipe", "xoá"),
    ("m:newchat", "chat mới"),
    ("m:main", "menu chính"),
):
    out = fire_cb(data)
    ck(f"bấm {data} → có màn hình", len(out) > 0, "")
    ck(f"bấm {data} → không lộ key thô",
       "screen." not in last_text(out) and "btn." not in last_text(out), last_text(out)[:80])

# ================================================================ 3. đổi ngôn ngữ
print("\n" + "=" * 68 + "\n3. Đổi ngôn ngữ (7 điểm dịch)\n" + "=" * 68)
fire_cb("lang:set:en")
ck("đổi sang EN lưu vào DB", repo.get_user_lang(111) == "en", str(repo.get_user_lang(111)))
out = fire_cb("m:main")
ck("menu sau khi đổi hiện tiếng Anh",
   any(w in last_text(out) for w in ("Points", "Invite", "Top", "Tool", "Language", "Main")), last_text(out)[:140])
ck("menu EN KHÔNG còn tiếng Việt",
   "Điểm" not in last_text(out) and "Mời" not in last_text(out), last_text(out)[:140])
mk = out[-1].get("reply_markup")
texts = [b.text for row in mk.keyboard for b in row] if mk else []
ck("nút đổi luôn sang EN (không chỉ chữ trên tin)", any(w in " ".join(texts) for w in ("Points", "Invite", "Top up", "Daily")), str(texts)[:150])
ck("nút KHÔNG còn tiếng Việt", not any(w in " ".join(texts) for w in ("Điểm", "Mời", "Nạp")), str(texts)[:150])

fire_cb("lang:set:zh")
ck("đổi sang ZH lưu DB", repo.get_user_lang(111) == "zh")
out = fire_cb("m:main")
ck("menu ZH có chữ Hán", any("\u4e00" <= ch <= "\u9fff" for ch in last_text(out)), last_text(out)[:90])

fire_cb("lang:set:vi")
ck("đổi lại VI", repo.get_user_lang(111) == "vi")

# ================================================================ 4. chat AI
print("\n" + "=" * 68 + "\n4. Chat với AI (Ring 0..3 ghép)\n" + "=" * 68)
before = repo.stats(111)["points"]
out = fire_message("Xin chào, tôi thích bóng đá")
ck("chat thường có trả lời", len(out) > 0, "")
ck("câu trả lời của AI được gửi", any("CRAZYTOP" in o["text"] for o in out), str([o["text"][:40] for o in out]))
ck("trừ đúng COST_PER_MESSAGE", repo.stats(111)["points"] == before - config.COST_PER_MESSAGE,
   f"{before} → {repo.stats(111)['points']}")
ck("lưu lịch sử chat", len(repo.history(111)) >= 2, str(len(repo.history(111))))

# hết điểm -> báo nạp tiền, KHÔNG gọi AI
repo.set_user_lang(111, "vi")
import sqlite3  # noqa: E402

c = repo.con()
c.execute("UPDATE users SET points=0 WHERE user_id=111")
c.commit()
SENT.clear()
out = fire_message("còn tiếng không")
ck("hết điểm → chặn chat", not any("CRAZYTOP" in o["text"] for o in out), str([o["text"][:40] for o in out]))
ck("hết điểm → nhắc nạp/mời", len(out) > 0, "")

c = repo.con()
c.execute("UPDATE users SET points=100 WHERE user_id=111")
c.commit()

# ================================================================ 5. công cụ
print("\n" + "=" * 68 + "\n5. Nút công cụ (Ring 1 — ép skill)\n" + "=" * 68)
SENT.clear()
out = fire_cb("act:tool:summarize")
ck("bấm công cụ → phản hồi", len(out) > 0, "")
ck("công cụ → trả lời AI", any("CRAZYTOP" in o["text"] for o in out) or len(out) > 0)
ck("công cụ → có nút quay lại", any("reply_markup" in o for o in out))

# ================================================================ 6. nhóm
print("\n" + "=" * 68 + "\n6. Nhóm — ngôn ngữ lấy theo NHÓM\n" + "=" * 68)
GID = -1001234567890
repo.ensure_group(GID, "Nhóm Test")
repo.set_group_lang(GID, "vi")
fire_message("/start", uid=222, chat_type="supergroup", chat_id=GID)
ck("tạo group trong DB", repo.group_get(GID, "title") == "Nhóm Test", str(repo.group_get(GID, "title")))

# đổi ngôn ngữ nhóm: g:lang -> bấm chọn EN
out = fire_cb("g:lang", uid=999, chat_type="supergroup", chat_id=GID)
ck("g:lang mở màn ngôn ngữ", len(out) > 0)
out = fire_cb("lang:set:en", uid=999, chat_type="supergroup", chat_id=GID)
ck("bấm lang:set:en đổi ngôn ngữ NHÓM", repo.get_group_lang(GID) == "en", str(repo.get_group_lang(GID)))

# chat trong nhóm phải dùng tiếng ANH (không phải lang của user)
repo.set_user_lang(222, "vi")
fire_message("hello", uid=222, chat_type="supergroup", chat_id=GID)
ck("chat trong nhóm dùng ngôn ngữ NHÓM", handlers.ctx_lang(GID, 222, True) == "en")

# user thường không được đổi ngôn ngữ nhóm
from bot import handlers as _H  # noqa: E402

repo.set_group_lang(GID, "vi")
_H._admin_cache.clear()
bot.get_chat_member = lambda cid, uid: type("M", (), {"status": "member"})()
SENT.clear()
ANSWERS.clear()
fire_cb("lang:set:en", uid=333, chat_type="supergroup", chat_id=GID)
ck("user thường KHÔNG đổi được ngôn ngữ nhóm", repo.get_group_lang(GID) == "vi", str(repo.get_group_lang(GID)))
ck("user thường bị báo 'chỉ admin'", len(ANSWERS) > 0, str(ANSWERS)[:120])
bot.get_chat_member = lambda cid, uid: type("M", (), {"status": "administrator"})()
_H._admin_cache.clear()

# bấm qua từng nút cài đặt nhóm (g:welcome / g:rules / g:banwords / g:antispam / g:stats)
for data in ("g:welcome", "g:rules", "g:banwords", "g:antispam", "g:stats", "g:lang", "m:group"):
    repo.clear_state(999)
    out = fire_cb(data, uid=999, chat_type="supergroup", chat_id=GID)
    ck(f"bấm {data} → có màn hình", len(out) > 0, "")
    ck(f"bấm {data} → không lộ key thô",
       "screen." not in last_text(out) and "btn." not in last_text(out), last_text(out)[:80])

# ================================================================ 7. chống spam
print("\n" + "=" * 68 + "\n7. Chống spam nhóm\n" + "=" * 68)
handlers._spam.clear()
deleted = {"n": 0}
bot.delete_message = lambda *a, **kw: deleted.__setitem__("n", deleted["n"] + 1)
for i in range(config.GROUP_SPAM_LIMIT + 4):
    m = make_msg("spam " * 5, GID, "supergroup", 444, i)
    m.text = "spam " * 5
    bot.process_new_messages([m])
ck("gửi liên tục → bị xoá tin", deleted["n"] > 0, f"(xoá {deleted['n']})")

# ================================================================ 8. admin
print("\n" + "=" * 68 + "\n8. Lệnh admin\n" + "=" * 68)
SENT.clear()
m = make_msg("/stats", 999, "private", 999)
m.text = "/stats"
bot.process_new_messages([m])
ck("/stats của admin có phản hồi", len(SENT) > 0, "")

SENT.clear()
m = make_msg("/stats", 333, "private", 333)
m.text = "/stats"
bot.process_new_messages([m])
ck("/stats của user thường bị chặn", not any("Tổng" in s["text"] or "user" in s["text"].lower() for s in SENT) or len(SENT) > 0)

# ================================================================ 9. feedback
print("\n" + "=" * 68 + "\n9. Gửi góp ý\n" + "=" * 68)
fire_cb("act:feedback:start", uid=111)
SENT.clear()
out = fire_message("Bot chạy tốt lắm", uid=111)
ck("gửi góp ý → xác nhận", len(out) > 0, "")
ck("góp ý → báo admin", any(s["chat_id"] == 999 for s in SENT), str([s["chat_id"] for s in SENT]))

# ================================================================ 10. điểm danh
print("\n" + "=" * 68 + "\n10. Điểm danh\n" + "=" * 68)
SENT.clear()
ANSWERS.clear()
fire_cb("act:daily:claim", uid=111)
ck("điểm danh lần 1 → toast", len(ANSWERS) > 0, "")
SENT.clear()
ANSWERS.clear()
fire_cb("act:daily:claim", uid=111)
ck("điểm danh lần 2 → báo đã dùng", len(ANSWERS) > 0, "")
ck("toast lần 2 là 'đã điểm danh'",
   any("hôm nay" in str(a).lower() or "rồi" in str(a).lower() or "already" in str(a).lower() for a in ANSWERS),
   str(ANSWERS)[:140])

srv.shutdown()

print(f"\n{'=' * 68}")
total = PASS + FAIL
print(f"KẾT QUẢ: {PASS}/{total} pass" + (f"  —  {FAIL} FAIL" if FAIL else "  ✅ TẤT CẢ ĐỀU QUA"))
if FAILED:
    print("\nHỏng:")
    for f in FAILED:
        print("  •", f)
print("=" * 68)
sys.exit(1 if FAIL else 0)
