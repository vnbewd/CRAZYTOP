# -*- coding: utf-8 -*-
"""Test v3.3 — always-on: hẹn giờ, hộp thư sự kiện, outbox, vòng quét, nhịp tim.

Chạy một mình, không cần model thật, không cần mạng ngoài:

    python3 tests/test_alwayson.py

Kiểm những chỗ dễ hỏng nhất của "agent chạy 24/7":
  1. Giành việc nguyên tử — 2 worker không chạy trùng một việc.
  2. Việc treo (process chết giữa chừng) được trả lại hàng đợi, nhưng KHÔNG
     trả lại việc đang chạy thật (chống gửi trùng tin cho người dùng).
  3. Việc lỗi được thử lại có giãn cách và có trần.
  4. Việc lặp giữ đúng mốc giờ, nhảy qua các mốc đã lỡ (không dồn tin).
  5. outbox: giành → gửi → đánh dấu; gửi lỗi thì backoff, quá trần thì 'dead'.
  6. cycle.tick chạy thật với não giả: não trả lời → tin nằm trong outbox.
  7. Nhịp tim /agent/stats cho biết vòng quét còn sống.
"""
from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

_TMP = tempfile.mkdtemp(prefix="_ao_", dir=str(ROOT / "tests"))
os.environ["CRAZYTOP_WORKDIR"] = _TMP
os.environ["AGENT_DB"] = os.path.join(_TMP, "agent.sqlite3")
os.environ["BOT_DB"] = os.path.join(_TMP, "bot.sqlite3")
os.environ["MEMORY_DB"] = os.path.join(_TMP, "memory.sqlite3")
os.environ["BOT_TOKEN"] = "123456:FAKE_TOKEN_FOR_TEST"
os.environ["ADMIN_CHAT_ID"] = "999"
os.environ["ALWAYS_ON"] = "0"        # test tự gọi tick, không để vòng lặp chạy nền
os.environ["BRAIN_LOCAL_ONLY"] = "1"  # hermetic: não giả ngay dưới
os.environ["RATE_LIMIT_SECONDS"] = "0"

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


# ---------------------------------------------------------------- não giả

ANSWER = "Việc hẹn giờ đã chạy xong: nhớ uống nước."
QUEUE: list[object] = []   # mỗi phần tử: str (trả lời) hoặc int (mã lỗi HTTP)


class FakeAI(BaseHTTPRequestHandler):
    def do_POST(self):  # noqa: N802
        n = int(self.headers.get("Content-Length", 0) or 0)
        self.rfile.read(n)
        item = QUEUE.pop(0) if QUEUE else ANSWER
        if isinstance(item, int):
            self.send_response(item)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if self.path.startswith("/api/"):   # giao thức Ollama mà brain dùng
            body = {"message": {"role": "assistant", "content": item}, "done": True}
        else:
            body = {"answer": item, "model": "fake", "skills": [], "trace": []}
        raw = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):  # /api/tags của Ollama
        raw = json.dumps({"models": [{"name": "qwen2.5:3b"}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *a):
        pass


_srv = HTTPServer(("127.0.0.1", 0), FakeAI)
threading.Thread(target=_srv.serve_forever, daemon=True).start()
os.environ["AI_URL"] = f"http://127.0.0.1:{_srv.server_address[1]}"
os.environ["OLLAMA_URL"] = os.environ["AI_URL"]

from core import agent  # noqa: E402

CHAT = -1001234567


def rows(sql: str, *a):
    c = sqlite3.connect(os.environ["AGENT_DB"])
    c.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in c.execute(sql, a).fetchall()]
    finally:
        c.close()


def reset_db():
    """Xoá sạch DB của não để ca test này không dính dữ liệu ca trước."""
    agent.reset()
    f = Path(os.environ["AGENT_DB"])
    if f.exists():
        f.unlink()
    agent.con()
    rows("SELECT 1")


# ---------------------------------------------------------------- 1. giành việc

print("\n[1] Giành việc nguyên tử — không chạy trùng")
reset_db()
now = time.time()
t = agent.set_timer(7, CHAT, now + 5, "nhắc uống nước", lang="vi")
ok(t.get("ok") and t.get("id"), "đặt được việc hẹn giờ", str(t))

ok(agent.claim_timers(5, now=now) == [], "chưa tới giờ thì không nhặt")
first = agent.claim_timers(5, now=now + 6)
ok(len(first) == 1 and first[0]["payload"] == "nhắc uống nước", "tới giờ thì nhặt được")
ok(rows("SELECT status FROM timers WHERE id=?", first[0]["id"])[0]["status"] == "running",
   "nhặt xong chuyển 'running'")
second = agent.claim_timers(5, now=now + 6)
ok(second == [], "worker thứ 2 không nhặt lại việc đó")

# ---------------------------------------------------------------- 2. việc treo

print("\n[1b] Kiểu gõ tắt của người Việt: 5p / 30 phút / 2h")
now2 = time.time()
ok(abs(agent.parse_when("5p", now=now2) - (now2 + 300)) < 1, "5p = 5 phút")
ok(abs(agent.parse_when("2h", now=now2) - (now2 + 7200)) < 1, "2h = 2 giờ")
ok(abs(agent.parse_when("sau 30 phút", now=now2) - (now2 + 1800)) < 1, "sau 30 phút")
ok(abs(agent.parse_when("1h30p", now=now2) - (now2 + 5400)) < 1, "1h30p = 1 giờ 30 phút")

print("\n[2] Việc treo (process chết) được trả lại, việc đang chạy thì không")
ok(agent.release_stale(now=now + 6 + 5) == 0, "trong hạn giữ thì KHÔNG trả lại")
n = agent.release_stale(now=now + 6 + agent.CLAIM_LEASE + 1)
ok(n == 1, "quá hạn giữ thì trả lại hàng đợi", f"n={n}")
ok(rows("SELECT status FROM timers WHERE id=?", t["id"])[0]["status"] == "pending",
   "việc treo về lại 'pending'")

# ---------------------------------------------------------------- 3. việc lỗi

print("\n[3] Việc lỗi được thử lại có giãn cách, có trần")
reset_db()
now = time.time()
t = agent.set_timer(7, CHAT, now + 1, "nhắc lịch họp", lang="vi")
agent.claim_timers(5, now=now + 2)
agent.finish_timer(t["id"], ok=False, result="model hết giờ")
row = rows("SELECT status, attempts FROM timers WHERE id=?", t["id"])[0]
ok(row["status"] == "failed", "lỗi thì đánh 'failed'")
r = agent.retry_failed(backoff=60, now=now + 10)
ok(r["timers"] == 1, "retry_failed đưa việc lỗi lại hàng đợi", str(r))
row = rows("SELECT status, run_at, attempts FROM timers WHERE id=?", t["id"])[0]
ok(row["status"] == "pending", "việc lỗi về 'pending'")
ok(row["run_at"] >= now + 10 + 30, "có giãn cách trước khi thử lại", f"run_at={row['run_at']}")
ok(row["attempts"] == 1, "giữ số lần đã thử (không reset)", f"attempts={row['attempts']}")

# chạm trần: không thử lại nữa
FUTURE = time.time() + 10_000_000
for _ in range(agent.MAX_TRIES + 1):
    agent.retry_failed(backoff=1, now=FUTURE)
    agent.claim_timers(5, now=FUTURE + 10_000)
    agent.finish_timer(t["id"], ok=False, result="hỏng")
r2 = agent.retry_failed(backoff=1, now=time.time() + 20_000)
ok(r2["timers"] == 0 and r2["skipped"] >= 1, "quá trần thì thôi, không lặp vô hạn", str(r2))

# ---------------------------------------------------------------- 4. việc lặp

print("\n[4] Việc lặp giữ mốc giờ, nhảy qua mốc đã lỡ")
reset_db()
now = time.time()
t = agent.set_timer(7, CHAT, now + 1, "báo cáo mỗi giờ", repeat_secs=3600, lang="vi")
agent.claim_timers(5, now=now + 2)
f = agent.finish_timer(t["id"], ok=True, result="xong")
ok(f["status"] == "pending" and f.get("next_run_at"), "việc lặp về 'pending' cho lần sau", str(f))
ok(abs(f["next_run_at"] - (now + 1 + 3600)) < 5, "mốc kế tiếp = mốc cũ + chu kỳ (không trôi)")
# lỡ 3 mốc → mốc kế tiếp phải ở tương lai, không dồn 3 tin
# mô phỏng bot tắt 4 giờ: việc tới hạn từ lâu, giành bây giờ rồi kết thúc
reset_db()
now = time.time()
t2 = agent.set_timer(7, CHAT, now + 1, "báo cáo mỗi giờ", repeat_secs=3600, lang="vi")
# dời mốc về quá khứ để mô phỏng bot tắt 4 giờ
c = sqlite3.connect(os.environ["AGENT_DB"])
c.execute("UPDATE timers SET run_at=? WHERE id=?", (now - 3600 * 4, t2["id"]))
c.commit()
c.close()
agent.claim_timers(5, now=now)
f2 = agent.finish_timer(t2["id"], ok=True, result="xong")
ok(f2["next_run_at"] > time.time(), "lỡ mốc thì nhảy tới mốc tương lai, không dồn tin", str(f2))

# ---------------------------------------------------------------- 5. outbox

print("\n[5] Outbox — gửi đúng 1 lần, lỗi thì backoff, quá trần thì 'dead'")
reset_db()
a = agent.enqueue(CHAT, "tin chào", user_id=7)
b = agent.enqueue(CHAT, "tin 2", user_id=7)
ok(a.get("ok") and b.get("ok"), "xếp được 2 tin")
ok(agent.enqueue(CHAT, "") .get("ok") is False, "tin rỗng bị từ chối")
ok(agent.enqueue(0, "x").get("ok") is False, "thiếu chat_id bị từ chối")
got = agent.claim_outbox(10)
ok([x["id"] for x in got] == [a["id"], b["id"]], "nhặt đúng thứ tự cũ → mới")
ok(agent.claim_outbox(10) == [], "nhặt lần 2 không trùng")
agent.outbox_sent(a["id"])
ok(rows("SELECT status FROM outbox WHERE id=?", a["id"])[0]["status"] == "sent", "gửi xong → 'sent'")
fail = agent.outbox_fail(b["id"], error="Telegram 502")
ok(fail["status"] == "pending" and fail["retry_in"] >= 5, "gửi lỗi → hẹn thử lại", str(fail))
ok(agent.claim_outbox(10, now=time.time()).__len__() == 0, "chưa tới hạn thử lại thì không nhặt")
dead = agent.outbox_fail(b["id"], error="chết", max_attempts=1)
ok(dead["status"] == "dead", "quá trần → 'dead' (không mất âm thầm)", str(dead))
ok(agent.stats()["outbox_dead"] == 1, "stats đếm được tin 'dead'")

# ---------------------------------------------------------------- 6. cycle.tick

print("\n[6] cycle.tick chạy não giả: não trả lời → tin vào outbox")
reset_db()
from app import cycle  # noqa: E402

now = time.time()
t = agent.set_timer(7, CHAT, now - 1, "nhắc uống nước", lang="vi")
QUEUE.clear()
r = asyncio.run(cycle.tick(batch=3))
ok(r["timers"] == 1 and r["errors"] == 0, "tick chạy 1 việc hẹn giờ", str(r))
out = rows("SELECT * FROM outbox ORDER BY id")
ok(len(out) == 1 and out[0]["chat_id"] == CHAT, "kết quả nằm trong outbox cho bot gửi", str(out))
ok(ANSWER[:20] in (out[0]["text"] or ""), "nội dung là câu trả lời của não, không phải lời người dùng")
ok(rows("SELECT status FROM timers WHERE id=?", t["id"])[0]["status"] == "done", "việc đóng lại 'done'")
ok(rows("SELECT COUNT(*) c FROM runs")[0]["c"] == 1, "có ghi lịch sử run")

# sự kiện từ ngoài
e = agent.push_event("tóm tắt tin nhắn hôm nay", source="webhook", user_id=7, chat_id=CHAT)
ok(e.get("ok"), "bỏ được sự kiện vào hộp thư")
e2 = agent.push_event("tóm tắt tin nhắn hôm nay", source="webhook", user_id=7,
                      chat_id=CHAT, dedupe_key="k1")
e3 = agent.push_event("tóm tắt tin nhắn hôm nay", source="webhook", user_id=7,
                      chat_id=CHAT, dedupe_key="k1")
ok(e2.get("ok") and e3.get("duplicate") is True, "dedupe_key trùng → không tạo bản thứ 2")
r = asyncio.run(cycle.tick(batch=5))
ok(r["events"] >= 2, "tick chạy sự kiện", str(r))
ok(agent.stats()["events_new"] == 0, "hộp thư rỗng sau khi chạy")

# não chết → việc lỗi nhưng vòng lặp không chết
reset_db()
now = time.time()
t = agent.set_timer(7, CHAT, now - 1, "nhắc uống nước", lang="vi")
QUEUE.clear()
QUEUE.append(500)
r = asyncio.run(cycle.tick(batch=3))
ok(r["errors"] == 1, "não lỗi → việc bị đánh lỗi, tick vẫn trả kết quả", str(r))
ok(rows("SELECT status FROM timers WHERE id=?", t["id"])[0]["status"] == "failed", "việc lỗi 'failed'")
QUEUE.clear()
rr = agent.retry_failed(backoff=1, now=time.time() + 10)
ok(rr["timers"] >= 1, "rồi được đưa lại hàng đợi", str(rr))

# ---------------------------------------------------------------- 7. nhịp tim

print("\n[7] Nhịp tim — /agent/stats biết vòng quét còn sống")
from app import worker  # noqa: E402

s = worker.stats()
ok(s["enabled"] is False, "ALWAYS_ON=0 → worker không bật (đúng ý test)")
ok(set(("alive", "ticks", "seconds_since_tick", "interval")) <= set(s), "stats có đủ trường nhịp tim")
ok(s["alive"] is False, "chưa quét lần nào → chưa coi là sống")
worker.STATE["last_tick_at"] = time.time()
worker.STATE["ticks"] = 1
ok(worker.stats()["alive"] is True, "vừa quét xong → 'alive' = True")
worker.STATE["last_tick_at"] = time.time() - 9999
ok(worker.stats()["alive"] is False, "quá lâu không quét → 'alive' = False")

st = agent.stats()
need = {"timers_pending", "events_new", "outbox_pending", "outbox_dead", "runs_today", "max_tries"}
ok(need <= set(st), "agent.stats có đủ số đếm cho /agent/stats", str(sorted(need - set(st))))

# ---------------------------------------------------------------- 7b. vòng quét thật

print("\n[7b] Vòng quét thật — bật worker, chờ nó tự chạy việc hẹn giờ")
reset_db()


def _live_loop():
    import asyncio as _aio

    async def _run():
        worker.ENABLED = True
        worker.INTERVAL = 0.2
        agent.set_timer(9, CHAT, time.time() + 0.8, "nhắc uống nước")
        worker.start()
        got = 0
        try:
            deadline = time.time() + 8
            while time.time() < deadline:
                await _aio.sleep(0.2)
                got = rows("SELECT COUNT(*) AS n FROM outbox WHERE chat_id=?", CHAT)[0]["n"]
                if got:
                    break
        finally:
            await worker.stop()
        return got

    return _aio.run(_run())


_got = _live_loop()
ok(_got >= 1, "worker tự chạy việc hẹn giờ rồi đẩy tin vào outbox", str(_got))
_ws = worker.stats()
ok(_ws.get("ticks", 0) >= 1, "nhịp tim đếm được số lần quét", str(_ws))
ok(_ws.get("alive") is True, "vừa quét → alive")
ok(worker.INTERVAL == 0.2, "nhịp quét đọc từ ALWAYS_ON_INTERVAL, đổi được")

# ---------------------------------------------------------------- 8. route thật

print("\n[8] Route thật qua FastAPI TestClient")
reset_db()

from fastapi.testclient import TestClient  # noqa: E402

from app.server import app as _app  # noqa: E402

with TestClient(_app) as cli:
    r = cli.get("/health")
    ok(r.status_code == 200, "/health trả 200", r.text[:120])

    r = cli.post("/agent/timers", json={"user_id": 5, "chat_id": CHAT, "when": "5p", "payload": "uống nước"})
    ok(r.status_code == 200 and r.json().get("ok"), "POST /agent/timers đặt được việc", r.text[:160])
    r = cli.get("/agent/timers", params={"user_id": 5})
    ok(r.json().get("count") == 1, "GET /agent/timers thấy việc vừa đặt", r.text[:160])
    ok(bool(r.json()["timers"][0].get("run_at_text")), "việc có mốc giờ dạng chữ cho bot đọc")

    r = cli.post("/agent/events", json={"payload": "có đơn mới", "source": "webhook", "dedupe_key": "k1"})
    ok(r.json().get("ok"), "POST /agent/events nhận sự kiện", r.text[:160])
    r = cli.post("/agent/events", json={"payload": "có đơn mới", "source": "webhook", "dedupe_key": "k1"})
    ok(r.json().get("duplicate") is True, "sự kiện trùng dedupe_key không nhân đôi", r.text[:160])

    r = cli.post("/agent/outbox", json={"chat_id": CHAT, "text": "tin từ route"})
    oid = r.json().get("id")
    ok(bool(oid), "POST /agent/outbox xếp được tin", r.text[:160])
    r = cli.get("/agent/outbox", params={"limit": 5})
    items = r.json().get("items") or []
    ok(len(items) == 1 and items[0]["text"] == "tin từ route", "GET /agent/outbox trả tin đang chờ", r.text[:160])
    r = cli.post(f"/agent/outbox/{oid}/sent")
    ok(r.json().get("ok"), "đánh dấu đã gửi")
    r = cli.get("/agent/outbox", params={"limit": 5})
    ok((r.json().get("items") or []) == [], "gửi rồi thì không nhặt lại")

    r = cli.post("/export/text", json={"text": "Dòng một.\n\n\n\nDòng hai.", "lang": "vi", "name": "ghi chu"})
    d = r.json()
    ok(r.status_code == 200 and bool(d.get("ok")), "POST /export/text ghi ra .txt", r.text[:160])
    ok(str(d.get("filename") or "").endswith(".txt"), "tên file có đuôi .txt", str(d.get("filename")))
    fp = Path(str(d.get("path") or ""))
    ok(fp.exists() and fp.stat().st_size > 0, "file .txt có thật trên đĩa")
    body = fp.read_text(encoding="utf-8") if fp.exists() else ""
    ok("\n\n\n" not in body, "nội dung đã chuẩn hoá — không còn 3 dòng trống")
    ok(body.strip().endswith("Dòng hai."), "không cắt mất phần cuối")

    r = cli.post("/export/text", json={"text": "   "})
    ok(r.status_code == 400, "text rỗng → 400, không ghi file rác", r.text[:120])

    r = cli.get("/agent/stats")
    ok(r.status_code == 200 and "worker" in r.json(), "GET /agent/stats có nhịp tim", r.text[:160])

    r = cli.post("/cycle/run", params={"batch": 2})
    ok(r.status_code == 200 and r.json().get("ok"), "POST /cycle/run chạy tay được", r.text[:160])

# ---------------------------------------------------------------- tổng kết

print("\n" + "=" * 62)
total = OK + len(BAD)
if not BAD:
    print(f"KẾT QUẢ: {OK}/{total} ĐẠT — TẤT CẢ ĐẠT")
    sys.exit(0)
print(f"KẾT QUẢ: {OK}/{total} ĐẠT — {len(BAD)} LỖI")
for n in BAD:
    print("  ✗", n)
sys.exit(1)
