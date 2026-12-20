# -*- coding: utf-8 -*-
"""Test v3.3: xuất file .txt đúng nội dung (không xuất lại lời người dùng).

Ba tầng, chạy được một mình (không cần model, không cần mạng ngoài):
  1. intent.export_request  — nhận diện câu "xuất file txt ..." và lấy chủ đề
  2. app/exporter           — bộ lọc (xin lỗi / chép lời), tên file, export_text
  3. bot/handlers           — bắn message thật qua TeleBot giả, đọc file gửi đi

python3 tests/test_export.py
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

_TMP = tempfile.mkdtemp(prefix="_ex_", dir=str(ROOT / "tests"))
os.environ["CRAZYTOP_WORKDIR"] = _TMP
os.environ["BOT_DB"] = os.path.join(_TMP, "bot.sqlite3")
os.environ["MEMORY_DB"] = os.path.join(_TMP, "memory.sqlite3")
os.environ["BOT_TOKEN"] = "123456:FAKE_TOKEN_FOR_TEST"
os.environ["ADMIN_CHAT_ID"] = "999"
os.environ["RATE_LIMIT_SECONDS"] = "0"
os.environ["ALWAYS_ON"] = "0"

OK = 0
BAD: list[str] = []


def ok(cond, name, extra=""):
    global OK
    if cond:
        OK += 1
        print(f"  ✓ {name}")
    else:
        BAD.append(name + (f" — {extra}" if extra else ""))
        print(f"  ✗ {name} {extra}")


# --------------------------------------------------- 0. não giả (HTTP /chat)

DOC = (
    "CẨM NANG NUÔI MÈO TRONG NHÀ\n"
    "1. Chọn cát vệ sinh: cát vón cục dễ dọn, thay 2 ngày một lần.\n"
    "2. Ăn uống: hạt khô kèm pate ướt, nước sạch đặt xa khay cát.\n"
    "3. Tiêm phòng: 3 mũi đầu (FVRCP, dại) rồi nhắc lại hằng năm.\n"
    "4. Chăm sóc: chải lông 2 lần/tuần, cắt móng 2 tuần/lần.\n"
)
REFUSAL = "Xin lỗi, mình không thể tạo file txt giúp bạn được."
QUEUE: list[str] = []


class FakeAI(BaseHTTPRequestHandler):
    def do_POST(self):  # noqa: N802
        n = int(self.headers.get("Content-Length", 0) or 0)
        self.rfile.read(n)
        answer = QUEUE.pop(0) if QUEUE else DOC
        raw = json.dumps({"answer": answer, "model": "fake", "skills": [], "trace": []}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *a):  # tắt log
        pass


_srv = HTTPServer(("127.0.0.1", 0), FakeAI)
threading.Thread(target=_srv.serve_forever, daemon=True).start()
os.environ["AI_URL"] = f"http://127.0.0.1:{_srv.server_address[1]}"

# --------------------------------------------------- nạp bot thật
import telebot  # noqa: E402
from telebot.types import Chat, Message, User  # noqa: E402

from app import exporter as textx  # noqa: E402
from bot import config, handlers, intent, repo  # noqa: E402

config.ADMIN_CHAT_ID = 999
config.RATE_LIMIT_SECONDS = 0
config.AI_URL = os.environ["AI_URL"]
config.AI_TOKEN = ""
config.AI_TIMEOUT = 20

bot = telebot.TeleBot("123456:FAKE_TOKEN_FOR_TEST", threaded=False)

SENT: list[dict] = []
DOCS: list[dict] = []


class _SentMsg:
    def __init__(self, mid):
        self.message_id = mid
        self.chat = type("C", (), {"id": 0})()
        self.text = ""


def _rec_send(chat_id, text, **kw):
    SENT.append({"chat_id": chat_id, "text": text, **kw})
    return _SentMsg(len(SENT))


def _rec_doc(chat_id, doc, **kw):
    try:
        body = doc.read().decode("utf-8") if hasattr(doc, "read") else str(doc)
    except Exception:  # noqa: BLE001
        body = ""
    DOCS.append({"chat_id": chat_id, "name": kw.get("visible_file_name"), "body": body})
    return _SentMsg(len(DOCS))


bot.send_message = _rec_send
bot.reply_to = lambda m, text, **kw: _rec_send(m.chat.id, text, **kw)
bot.edit_message_text = lambda text, **kw: True
bot.answer_callback_query = lambda *a, **kw: True
bot.get_chat_member = lambda cid, uid: type("M", (), {"status": "administrator"})()
bot.send_chat_action = lambda *a, **kw: True
bot.delete_message = lambda *a, **kw: True
bot.restrict_chat_member = lambda *a, **kw: True
bot.ban_chat_member = lambda *a, **kw: True
bot.send_document = _rec_doc
bot.get_chat_member_count = lambda *a, **kw: 42
bot.get_chat = lambda cid: type("C", (), {"id": cid, "title": "Nhóm Test", "type": "supergroup"})()

handlers.register(bot)


def fire(text: str, uid: int = 111):
    SENT.clear()
    DOCS.clear()
    m = Message(
        message_id=1,
        chat=Chat(uid, "private"),
        from_user=User(uid, False, "testuser", language_code="vi"),
        date=0,
        content_type="text",
        options={},
        json_string=None,
    )
    m.text = text
    bot.process_new_messages([m])
    return SENT, DOCS


# --------------------------------------------------- 1. nhận diện câu lệnh
print("\n[1] intent.export_request")
ok(intent.export_request("xuất file txt nội dung bạn muốn viết") == intent.FREE_TOPIC,
   "câu 'nội dung bạn muốn viết' → FREE_TOPIC")
ok(intent.export_request("viet bai tho ve me roi xuat file txt") == "bai tho ve me",
   "câu không dấu vẫn nhận + lấy đủ chủ đề", str(intent.export_request("viet bai tho ve me roi xuat file txt")))
ok(intent.export_request("viết bài thơ về mẹ rồi xuất file txt") == "bài thơ về mẹ",
   "câu có dấu lấy đủ chủ đề", str(intent.export_request("viết bài thơ về mẹ rồi xuất file txt")))
ok(intent.export_request("xuất file txt") == "", "câu trống chủ đề → \"\" (dùng lại lời đáp trước)")
ok(intent.export_request("xuất lại câu trả lời thành file txt") == "", "xuất lại lời đáp → \"\"")
ok(intent.export_request("file txt là gì?") is None, "câu hỏi về file txt → None (chat thường)")
ok(intent.export_request("chào bạn") is None, "chat thường → None")

# --------------------------------------------------- 2. bộ lọc trong exporter
print("\n[2] app/exporter")
ok(textx.looks_like_refusal(REFUSAL) is True, "bắt câu xin lỗi")
ok(textx.looks_like_refusal(DOC) is False, "không bắt nhầm tài liệu thật")
echo = "Đây là nội dung bạn muốn viết:\n" + DOC
ok(textx.looks_like_echo("xuất file txt nội dung bạn muốn viết", echo) is False,
   "tài liệu thật kèm dòng mào đầu KHÔNG bị coi là chép lời")
ok(textx.looks_like_echo("xuất file txt nội dung bạn muốn viết",
                         "Dưới đây là yêu cầu: xuất file txt nội dung bạn muốn viết") is True,
   "bắt câu chép lại yêu cầu")
ok(textx.looks_like_echo("xuất file txt nội dung bạn muốn viết", DOC) is False, "không bắt nhầm tài liệu thật")
stripped = textx.strip_echo_head("xuất file txt nội dung bạn muốn viết", echo)
ok(stripped.startswith("CẨM NANG"), "bỏ được phần chép lời ở đầu", stripped[:40])
ok(textx.clean_text("<b>CẨM NANG</b>\n\n\n nuôi mèo ") == "CẨM NANG\n\nnuôi mèo",
   "clean_text bỏ tag HTML + dòng trống thừa", repr(textx.clean_text("<b>CẨM NANG</b>\n\n\n nuôi mèo ")))
name = textx.filename_from_request("viết bài thơ về mẹ rồi xuất file txt")
ok("thơ" in name and "mẹ" in name, "tên file lấy đủ chủ đề", name)
ok("txt" not in name.lower(), "tên file không còn chữ 'txt' thừa", name)
ok(not any(ch in name for ch in ' /\\:*?"<>|'), "tên file an toàn", name)

p = textx.write_txt("Nội dung tiếng Việt có dấu", "kiem-tra", Path(_TMP) / "out")
ok(p.exists() and "tiếng Việt" in p.read_text(encoding="utf-8"), "write_txt ghi UTF-8 đọc lại được")

# --------------------------------------------------- 3. export_text (thử lại khi model xin lỗi)
print("\n[3] export_text — model xin lỗi rồi viết lại")
calls = {"n": 0}


async def _fake_regen(question: str, lang: str = "vi") -> str:
    calls["n"] += 1
    return DOC


_orig_regen = textx.regen
textx.regen = _fake_regen
try:
    import asyncio

    path, body, retried = asyncio.run(
        textx.export_text("xuất file txt nội dung bạn muốn viết", REFUSAL, out_dir=Path(_TMP) / "out2")
    )
    ok(retried is True and body.startswith("CẨM NANG"), "gặp câu xin lỗi → sinh lại, lấy tài liệu thật", body[:30])
    ok("tiếng Việt" not in body and "Xin lỗi" not in body, "file không còn câu xin lỗi")
    ok(path.exists() and path.read_text(encoding="utf-8-sig").startswith("CẨM NANG"),
       "file ghi đúng nội dung (UTF-8 có BOM để Notepad Windows không lỗi font)")
finally:
    textx.regen = _orig_regen

# --------------------------------------------------- 4. chạy thật qua handler
print("\n[4] handler — 'xuất file txt nội dung bạn muốn viết'")
QUEUE.clear()
QUEUE.extend([REFUSAL, DOC])
sent, docs = fire("xuất file txt nội dung bạn muốn viết")
ok(len(docs) == 1, "có gửi đúng 1 file", f"{len(docs)} file")
if docs:
    d = docs[0]
    ok(d["body"].startswith("CẨM NANG"), "nội dung file là tài liệu, không phải lời xin lỗi", d["body"][:40])
    ok("xuất file txt" not in d["body"].lower(), "file KHÔNG chép lại yêu cầu của người dùng", d["body"][:60])
    ok((d["name"] or "").endswith(".txt"), "file có đuôi .txt", str(d["name"]))
    ok("xuat-file-txt" not in (d["name"] or ""), "tên file không phải câu lệnh", str(d["name"]))
    ok("Xin lỗi" not in d["body"], "không lọt câu xin lỗi vào file")

print("\n[5] handler — 'viết bài thơ về mẹ rồi xuất file txt'")
QUEUE.clear()
QUEUE.append(DOC)
sent, docs = fire("viết bài thơ về mẹ rồi xuất file txt")
ok(len(docs) == 1, "gửi 1 file", f"{len(docs)} file")
if docs:
    ok("thơ" in (docs[0]["name"] or ""), "tên file theo chủ đề", str(docs[0]["name"]))
    ok("CẨM NANG" in docs[0]["body"], "nội dung lấy từ não (không phải lời người dùng)")

print("\n[6] handler — chat thường không bị biến thành file")
QUEUE.clear()
QUEUE.append("Chào bạn, mình là CRAZYTOP.")
sent, docs = fire("chào bạn")
ok(not docs, "không gửi file khi chỉ chào", f"{len(docs)} file")
ok(bool(sent), "vẫn trả lời bằng tin nhắn", f"{len(sent)} tin")

# --------------------------------------------------- kết quả
print("\n" + "=" * 62)
if BAD:
    print(f"KẾT QUẢ: {OK}/{OK + len(BAD)} ĐẠT — {len(BAD)} LỖI")
    for b in BAD:
        print("  ✗", b)
    sys.exit(1)
print(f"KẾT QUẢ: {OK}/{OK} ĐẠT — TẤT CẢ ĐẠT")
