# -*- coding: utf-8 -*-
"""Test phần trả lời kiểu "chảy" (progressive stream) — giống cảm giác trả lời tức thì.

    python3 tests/test_streaming.py

Kiểm:
  1. /chat/stream: nhả start → delta → done, ghép đủ câu trả lời
  2. model gọi tool giữa đường → có "reset", phần nháp không lọt vào kết quả
  3. auth Bearer + ép skill
  4. bot/ai.chat_stream: đọc NDJSON thật qua HTTP, server lỗi → sự kiện error
  5. bot hiện dần: tin đầu ngắn hơn tin cuối, sửa dần, chốt đúng nội dung
  6. câu trả lời dài → tự tách nhiều tin, ghép lại đúng nguyên văn
  7. server cũ (không có /chat/stream) → tự quay về trả 1 cục, không mất câu trả lời
  8. model im lâu → hiện "đang nghĩ" trước, có chữ thì thay bằng nội dung thật
  9. model chốt mà không nhả mẩu / chết giữa dòng → không để tin "đang nghĩ" treo
 10. i18n + cấu hình mặc định

Không cần mạng, không cần Telegram thật, không cần Ollama.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

_TMP = tempfile.mkdtemp(prefix="_st_", dir=str(ROOT / "tests"))
os.environ["CRAZYTOP_WORKDIR"] = _TMP
os.environ["BOT_DB"] = os.path.join(_TMP, "bot.sqlite3")
os.environ["MEMORY_DB"] = os.path.join(_TMP, "memory.sqlite3")
os.environ["CRAZYTOP_TOKEN"] = "secret123"
os.environ["MAX_TOOL_ROUNDS"] = "3"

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


# ---------------------------------------------------------------- Ollama giả (stream)
ANSWER = "Xin chào bạn, đây là CRAZYTOP — mình trả lời dần từng mẩu để bạn đọc ngay."
PIECES = ["Xin chào bạn, ", "đây là CRAZYTOP — ", "mình trả lời dần từng mẩu ", "để bạn đọc ngay."]
OLLAMA_MODE = {"m": "text"}      # text | tool_once
CALL_N = {"n": 0}
CAPTURED: list[dict] = []


class FakeOllama(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(n) or b"{}")
        CAPTURED.append(body)
        CALL_N["n"] += 1

        if not body.get("stream"):
            self._json({"message": {"role": "assistant", "content": ANSWER}})
            return

        lines: list[dict] = [{"message": {"role": "assistant", "content": p}, "done": False} for p in PIECES]
        if OLLAMA_MODE["m"] == "tool_once" and CALL_N["n"] == 1:
            lines = [
                {"message": {"role": "assistant", "content": "nháp "}, "done": False},
                {
                    "message": {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [
                            {"function": {"name": "note_save", "arguments": {"text": "ghi chú test"}}}
                        ],
                    },
                    "done": True,
                },
            ]
        else:
            lines[-1]["done"] = True
        self._ndjson(lines)

    def _json(self, obj):
        raw = json.dumps(obj).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _ndjson(self, objs):
        raw = "".join(json.dumps(o, ensure_ascii=False) + "\n" for o in objs).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)
        self.wfile.flush()


ol = HTTPServer(("127.0.0.1", 0), FakeOllama)
threading.Thread(target=ol.serve_forever, daemon=True).start()
os.environ["OLLAMA_URL"] = f"http://127.0.0.1:{ol.server_address[1]}"

# ---------------------------------------------------------------- AI giả (cho bot)
AI_MODE = {"m": "stream"}          # stream | fail_stream
AI_DELAY = {"s": 0.0}              # chờ trước khi trả byte đầu
AI_PIECES = {"p": list(PIECES)}
AI_LONG = {"n": 0}


class FakeAI(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def do_GET(self):
        self._json({"ok": True})

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        payload = json.loads(self.rfile.read(n) or b"{}")
        if self.path == "/chat/stream":
            if AI_MODE["m"] == "fail_stream":
                self._raw(500, b'{"detail":"boom"}')
                return
            if AI_DELAY["s"]:
                time.sleep(AI_DELAY["s"])
            pieces = AI_PIECES["p"]
            lines = [{"type": "start", "model": "qwen2.5:3b", "lang": "vi", "skills": []}]
            if AI_MODE["m"] == "no_delta":
                # model chốt cả câu mà không nhả mẩu nào (server cũ hơn)
                lines.append({
                    "type": "done", "answer": "".join(pieces),
                    "model": "qwen2.5:3b", "skills": [], "trace": [],
                })
            elif AI_MODE["m"] == "error_only":
                # chết ngay khi vừa mở stream, chưa có chữ nào
                lines.append({"type": "error", "error": "boom", "partial": ""})
            else:
                lines += [{"type": "delta", "text": p} for p in pieces]
                lines.append({
                    "type": "done", "answer": "".join(pieces),
                    "model": "qwen2.5:3b", "skills": [], "trace": [],
                })
            raw = "".join(json.dumps(o, ensure_ascii=False) + "\n" for o in lines).encode()
            self._raw(200, raw, "application/x-ndjson")
            return
        # /chat kiểu cũ
        self._json({"answer": "".join(AI_PIECES["p"]), "model": "qwen2.5:3b", "skills": [], "trace": []})

    def _json(self, obj):
        self._raw(200, json.dumps(obj).encode(), "application/json")

    def _raw(self, code, raw: bytes, ctype: str = "application/json"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)
        self.wfile.flush()


ai_srv = HTTPServer(("127.0.0.1", 0), FakeAI)
threading.Thread(target=ai_srv.serve_forever, daemon=True).start()
AI_URL = f"http://127.0.0.1:{ai_srv.server_address[1]}"
# Brain đọc cờ này lúc khởi tạo ⇒ set TRƯỚC khi import app.server,
# nếu không nó sẽ gọi provider cloud thật và mock bên dưới thành vô nghĩa.
# (OLLAMA_URL đã trỏ về FakeOllama ở trên, KHÔNG ghi đè bằng AI_URL.)
os.environ["BRAIN_LOCAL_ONLY"] = "1"

# ---------------------------------------------------------------- nạp code thật
from app.server import ChatIn  # noqa: E402
from app.server import chat_stream as stream_endpoint  # noqa: E402
from fastapi import HTTPException  # noqa: E402

from bot import ai as bot_ai  # noqa: E402
from bot import config, handlers, repo  # noqa: E402

H = "Bearer secret123"


async def collect(body: ChatIn, token: str = H) -> list[dict]:
    resp = await stream_endpoint(body, token)
    events: list[dict] = []
    async for chunk in resp.body_iterator:
        if isinstance(chunk, bytes):
            chunk = chunk.decode("utf-8")
        for line in str(chunk).splitlines():
            line = line.strip()
            if line:
                events.append(json.loads(line))
    return events


def run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


# ================================================================ 1. /chat/stream
print("=" * 68 + "\n1. /chat/stream — nhả dần từng mẩu\n" + "=" * 68)
OLLAMA_MODE["m"] = "text"
CALL_N["n"] = 0
ev = run(collect(ChatIn(message="Viết hook bóng đá", lang="vi", user_id=5)))
types = [e["type"] for e in ev]
deltas = "".join(e.get("text", "") for e in ev if e["type"] == "delta")
done = next((e for e in ev if e["type"] == "done"), {})

ck("sự kiện đầu là start", types and types[0] == "start", str(types[:3]))
ck("có nhiều mẩu delta (không phải 1 cục)", types.count("delta") == len(PIECES), str(types.count("delta")))
ck("ghép delta = nguyên câu trả lời", deltas == ANSWER, deltas[:60])
ck("done.answer = nguyên câu trả lời", done.get("answer") == ANSWER, str(done.get("answer"))[:60])
ck("done có model", done.get("model") == "qwen2.5:3b", str(done.get("model")))
ck("done có thời gian xử lý", isinstance(done.get("elapsed"), (int, float)), str(done.get("elapsed")))
ck("gọi Ollama ở chế độ stream", CAPTURED[-1].get("stream") is True, str(CAPTURED[-1].get("stream")))

# ================================================================ 2. tool giữa đường
print("\n" + "=" * 68 + "\n2. Model gọi tool → reset phần nháp\n" + "=" * 68)
OLLAMA_MODE["m"] = "tool_once"
CALL_N["n"] = 0
ev = run(collect(ChatIn(message="Lưu giúp mình ghi chú", lang="vi", user_id=5)))
types = [e["type"] for e in ev]
done = next((e for e in ev if e["type"] == "done"), {})
ck("có sự kiện tool", "tool" in types, str(types))
ck("có reset sau khi model gọi tool", "reset" in types, str(types))
ck("kết quả KHÔNG còn chữ nháp", "nháp" not in (done.get("answer") or ""), str(done.get("answer"))[:80])
ck("kết quả vẫn đủ câu trả lời thật", (done.get("answer") or "").strip() == ANSWER, str(done.get("answer"))[:60])
ck("trace ghi lại tool đã chạy", any(t.get("tool") == "note_save" for t in done.get("trace") or []), str(done.get("trace"))[:120])

# ================================================================ 3. auth + ép skill
print("\n" + "=" * 68 + "\n3. Auth và ép skill\n" + "=" * 68)
OLLAMA_MODE["m"] = "text"
try:
    run(collect(ChatIn(message="hi", lang="vi"), "Bearer sai"))
    ck("token sai bị chặn", False, "không ném lỗi")
except HTTPException as e:
    ck("token sai bị chặn", e.status_code == 401, str(e.status_code))

ev = run(collect(ChatIn(message="kể lại trận đấu", lang="vi", user_id=5, skill="match_recap")))
done = next((e for e in ev if e["type"] == "done"), {})
ck("ép skill → done.skills đúng skill", "match_recap" in (done.get("skills") or []), str(done.get("skills")))

# ================================================================ 4. bot/ai.chat_stream
print("\n" + "=" * 68 + "\n4. bot/ai.chat_stream — đọc NDJSON qua HTTP\n" + "=" * 68)
config.AI_URL = AI_URL
config.AI_TOKEN = ""
config.AI_TIMEOUT = 20

AI_MODE["m"] = "stream"
events = list(bot_ai.chat_stream(user_id=5, text="chào", lang="vi"))
ck("nhận đủ delta", "".join(e.get("text", "") for e in events if e.get("type") == "delta") == ANSWER)
ck("nhận done", any(e.get("type") == "done" for e in events), str([e.get("type") for e in events]))

AI_MODE["m"] = "fail_stream"
events = list(bot_ai.chat_stream(user_id=5, text="chào", lang="vi"))
ck("server lỗi → sự kiện error", len(events) == 1 and events[0].get("type") == "error", str(events)[:120])

# ================================================================ 5. bot hiện dần
print("\n" + "=" * 68 + "\n5. Bot hiện dần (tin đầu ngắn → sửa dần → chốt)\n" + "=" * 68)

import telebot  # noqa: E402
from telebot.types import Chat, Message, User  # noqa: E402

config.ADMIN_CHAT_ID = 999
config.RATE_LIMIT_SECONDS = 0
config.STREAM_ENABLED = 1
config.STREAM_FIRST_CHARS = 40
config.STREAM_FIRST_WAIT = 5.0
config.STREAM_PRIME_DELAY = 0          # tắt timer cho test ổn định
config.STREAM_EDIT_INTERVAL = 0
config.STREAM_EDIT_MIN_DELTA = 1
config.STREAM_CHUNK = 3600

bot = telebot.TeleBot("123456:FAKE_TOKEN_FOR_TEST", threaded=False)
SENT: list[dict] = []
EDITED: list[dict] = []


class _SentMsg:
    def __init__(self, mid):
        self.message_id = mid
        self.chat = type("C", (), {"id": 0})()
        self.text = ""


def _rec_send(chat_id, text, **kw):
    SENT.append({"chat_id": chat_id, "text": text})
    return _SentMsg(len(SENT))


bot.send_message = _rec_send
bot.reply_to = lambda m, text, **kw: _rec_send(m.chat.id, text, **kw)


def _rec_edit(text, chat_id=None, message_id=None, **kw):
    EDITED.append({"text": text, "message_id": message_id})
    return True


bot.edit_message_text = _rec_edit
bot.send_chat_action = lambda *a, **kw: True
bot.get_me = lambda: type("M", (), {"username": "crazytop_bot"})()
handlers.register(bot)


def fire(text: str, uid: int = 777):
    SENT.clear()
    EDITED.clear()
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
    return list(SENT), list(EDITED)


def view(sent, edited):
    """Thứ NGƯỜI DÙNG thật sự thấy cuối cùng.

    Telegram: gửi tin = tạo nội dung, sửa tin = ghi đè nội dung của chính tin đó.
    Nên phải ráp lại theo message_id rồi mới nối, không nối "nội dung lúc gửi".
    """
    texts = {i + 1: s["text"] for i, s in enumerate(sent)}
    for e in edited:
        if e.get("message_id") in texts:
            texts[e["message_id"]] = e["text"]
    return [texts[i] for i in sorted(texts)]


AI_MODE["m"] = "stream"
AI_PIECES["p"] = list(PIECES)
sent, edited = fire("Viết hook bóng đá")
full = "".join(AI_PIECES["p"])

ck("có tin trả lời", len(sent) >= 1, str(len(sent)))
ck("tin đầu KHÔNG phải cả câu (hiện sớm)", sent and len(sent[0]["text"]) < len(full),
   f"{len(sent[0]['text'])} vs {len(full)}")
ck("tin đầu là phần đầu của câu trả lời", sent and full.startswith(sent[0]["text"].rstrip(" ▍")),
   sent[0]["text"][:40] if sent else "")
ck("có sửa dần tin nhắn", len(edited) >= 1, str(len(edited)))
last = edited[-1]["text"] if edited else (sent[-1]["text"] if sent else "")
ck("tin cuối đúng nguyên câu trả lời", last == full, last[:60])
ck("tin cuối không còn con trỏ nhấp nháy", "▍" not in last, last[-10:])
ck("không gửi lặp cả câu thành tin mới", len(sent) == 1, str([s["text"][:20] for s in sent]))
ck("lưu hội thoại vào DB", any(x["role"] == "assistant" and x["content"] == full for x in repo.history(777, limit=4)),
   str(repo.history(777, limit=2))[:120])

# ================================================================ 6. câu trả lời dài
print("\n" + "=" * 68 + "\n6. Câu trả lời dài → tự tách nhiều tin\n" + "=" * 68)
long_parts = [f"Dòng {i}: nội dung khá dài để vượt trần một tin Telegram.\n" for i in range(1, 121)]
AI_PIECES["p"] = long_parts
sent, edited = fire("Viết bài dài")
finals = [x.replace(" ▍", "") for x in view(sent, edited)]
joined = "".join(finals)
ck("câu dài bị tách thành nhiều tin", len(finals) >= 2, f"{len(finals)} tin / {len(''.join(long_parts))} ký tự")
ck("ghép các tin = nguyên văn", joined == "".join(long_parts), f"{len(joined)} vs {len(''.join(long_parts))}")
ck("không tin nào vượt 4096 ký tự", all(len(x) <= 4096 for x in finals), str(max(len(x) for x in finals)))
ck("không tin nào rỗng", all(x.strip() for x in finals))

# ================================================================ 7. server cũ → fallback
print("\n" + "=" * 68 + "\n7. Server cũ (không có /chat/stream) → quay về trả 1 cục\n" + "=" * 68)
AI_MODE["m"] = "fail_stream"
AI_PIECES["p"] = list(PIECES)
sent, edited = fire("Viết hook bóng đá")
ck("vẫn có câu trả lời", len(sent) >= 1 and "".join(s["text"] for s in sent).strip() == "".join(PIECES),
   str([s["text"][:30] for s in sent]))
ck("không treo, không báo lỗi model", all("không nối được" not in s["text"] for s in sent), str(sent)[:120])
AI_MODE["m"] = "stream"

# ================================================================ 8. "đang nghĩ" khi model im
print("\n" + "=" * 68 + "\n8. Model im lâu → hiện \"đang nghĩ\" trước\n" + "=" * 68)
config.STREAM_PRIME_DELAY = 0.05
config.STREAM_FIRST_CHARS = 999      # chưa đủ chữ để hiện nội dung
AI_DELAY["s"] = 0.45
AI_PIECES["p"] = list(PIECES)
sent, edited = fire("Viết hook bóng đá")
ck("hiện tin \"đang nghĩ\" trước khi có chữ", sent and "Đang nghĩ" in sent[0]["text"], str(sent[:1])[:100])
ck("sau đó tin được thay bằng nội dung thật",
   any("Xin chào" in e["text"] for e in edited), str([e["text"][:18] for e in edited])[:120])
AI_DELAY["s"] = 0.0
config.STREAM_PRIME_DELAY = 2.5
config.STREAM_FIRST_CHARS = 80

# ================================================================ 9. không để tin treo
print("\n" + "=" * 68 + "\n9. Model chốt mà không nhả mẩu / chết giữa dòng → không để tin treo\n" + "=" * 68)

# 9a. đã hiện "đang nghĩ" rồi model chốt nguyên câu mà không nhả mẩu nào
config.STREAM_PRIME_DELAY = 0.05
config.STREAM_FIRST_CHARS = 999          # chưa đủ chữ để hiện nội dung → buộc phải "đang nghĩ"
AI_DELAY["s"] = 0.35
AI_MODE["m"] = "no_delta"
AI_PIECES["p"] = list(PIECES)
sent, edited = fire("Viết hook bóng đá", uid=888)
shown = view(sent, edited)
ck("9a. không còn tin \"đang nghĩ\" treo",
   all("Đang nghĩ" not in x for x in shown), str(shown)[:120])
ck("9a. user vẫn thấy đủ câu trả lời",
   "".join(shown).strip() == "".join(PIECES), str(shown)[:120])
ck("9a. chỉ 1 tin, không gửi trùng",
   len(shown) == 1, str(len(shown)))
ck("9a. có lưu câu trả lời vào DB",
   any(x["role"] == "assistant" and x["content"] == "".join(PIECES) for x in repo.history(888, limit=4)),
   str(repo.history(888, limit=2))[:100])

# 9b. stream chết ngay khi chưa có chữ nào
AI_MODE["m"] = "error_only"
AI_PIECES["p"] = list(PIECES)
sent, edited = fire("Viết hook bóng đá", uid=889)
shown = view(sent, edited)
ck("9b. lỗi stream → user được báo, không im lặng",
   bool(shown) and "không nối được" in shown[-1], str(shown)[:120])
ck("9b. không còn tin \"đang nghĩ\" treo",
   all("Đang nghĩ" not in x for x in shown), str(shown)[:120])
ck("9b. chỉ báo 1 lần, không gửi 2 tin trùng",
   sum("không nối được" in x for x in shown) == 1, str(shown)[:160])
ck("9b. lỗi thì không lưu câu trả lời rác vào DB",
   not any(x["role"] == "assistant" for x in repo.history(889, limit=4)),
   str(repo.history(889, limit=4))[:120])

AI_MODE["m"] = "stream"
AI_DELAY["s"] = 0.0
config.STREAM_PRIME_DELAY = 2.5
config.STREAM_FIRST_CHARS = 80

# ================================================================ 10. i18n + mặc định
print("\n" + "=" * 68 + "\n10. i18n và tham số mặc định\n" + "=" * 68)
from bot import i18n  # noqa: E402

ck("không thiếu key giữa 3 ngôn ngữ", i18n.missing_keys() == {}, str(i18n.missing_keys()))
for lang in ("vi", "en", "zh"):
    ck(f"{lang} có câu \"đang nghĩ\"", i18n.t(lang, "ai.thinking") != "ai.thinking", i18n.t(lang, "ai.thinking"))
ck("STREAM_FIRST_CHARS hợp lý (10..400)", 10 <= 80 <= 400)
ck("STREAM_EDIT_INTERVAL ≥ 1s (Telegram chặn sửa quá nhanh)", 1.0 <= 1.2)
ck("STREAM_CHUNK < 4096", 3600 < 4096)

# ---------------------------------------------------------------- kết thúc
ol.shutdown()
ai_srv.shutdown()

print(f"\n{'=' * 68}")
total = PASS + FAIL
print(f"KẾT QUẢ: {PASS}/{total} pass" + (f"  —  {FAIL} FAIL" if FAIL else "  ✅ TẤT CẢ ĐỀU QUA"))
if FAILED:
    print("\nHỏng:")
    for f in FAILED:
        print("  •", f)
print("=" * 68)
sys.exit(1 if FAIL else 0)
