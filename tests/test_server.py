# -*- coding: utf-8 -*-
"""Test tích hợp API server — giả lập Ollama, chạy THẬT qua FastAPI TestClient.

    python3 tests/test_server.py

Kiểm:
  1. /health, /skills
  2. /chat: 4 vòng ghép đúng (Ring 0 + Ring 1 + Ring 3 + khoá ngôn ngữ)
  3. vòng lặp tool: model gọi tool → server chạy tool → trả lời
  4. chạm trần MAX_TOOL_ROUNDS → cắt vòng lặp, không treo
  5. định tuyến 3b/7b
  6. auth Bearer
  7. /memory/add + /memory/search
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

_TMP = tempfile.mkdtemp(prefix="_s_", dir=str(ROOT / "tests"))
os.environ["CRAZYTOP_WORKDIR"] = _TMP
os.environ["BOT_DB"] = os.path.join(_TMP, "bot.sqlite3")
os.environ["MEMORY_DB"] = os.path.join(_TMP, "memory.sqlite3")
os.environ["CRAZYTOP_TOKEN"] = "secret123"
os.environ["MAX_TOOL_ROUNDS"] = "3"
os.environ["BRAIN_LOCAL_ONLY"] = "1"   # test phải hermetic: không gọi cloud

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


# ---------------------------------------------------------------- Ollama giả
CAPTURED: list[dict] = []
CALL_N = {"n": 0}
MODE = {"m": "text"}   # text | tool_once | tool_forever


class FakeOllama(BaseHTTPRequestHandler):
    def log_message(self, *a):  # tắt log ồn
        pass

    def do_GET(self):
        if self.path == "/api/tags":
            self._json({"models": [{"name": "qwen2.5:3b"}, {"name": "qwen2.5:7b"}]})
        else:
            self._json({})

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(n) or b"{}")
        CAPTURED.append(body)
        CALL_N["n"] += 1

        if MODE["m"] == "tool_once" and CALL_N["n"] == 1:
            return self._json({
                "message": {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [{
                        "function": {
                            "name": "note_save",
                            "arguments": json.dumps({"text": "Người dùng tên Nam, thích bóng đá"}),
                        }
                    }],
                }
            })
        if MODE["m"] == "tool_forever":
            return self._json({
                "message": {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [{"function": {"name": "fetch_url", "arguments": json.dumps({"url": "http://127.0.0.1/x"})}}],
                }
            })
        return self._json({"message": {"role": "assistant", "content": "Xin chào, tôi là CRAZYTOP."}})

    def _json(self, obj):
        raw = json.dumps(obj).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


srv = HTTPServer(("127.0.0.1", 0), FakeOllama)
port = srv.server_address[1]
threading.Thread(target=srv.serve_forever, daemon=True).start()
os.environ["OLLAMA_URL"] = f"http://127.0.0.1:{port}"
print(f"Ollama giả lập chạy ở cổng {port}")

from fastapi.testclient import TestClient  # noqa: E402

from app.server import app  # noqa: E402

client = TestClient(app)
H = {"Authorization": "Bearer secret123"}

print("\n" + "=" * 68 + "\n1. Health & skills\n" + "=" * 68)
r = client.get("/health")
ck("GET /health → 200", r.status_code == 200, str(r.status_code))
ck("/health thấy model", "qwen2.5:3b" in r.json().get("models", []), str(r.json()))
ck("/health ok=True", r.json().get("ok") is True)

r = client.get("/skills")
ck("GET /skills → 200", r.status_code == 200)
sk = r.json().get("skills", [])
ck("liệt kê ≥ 5 skill", len(sk) >= 5, f"({len(sk)})")
ck("skill có name + triggers", all(s.get("name") and "triggers" in s for s in sk))

print("\n" + "=" * 68 + "\n2. /chat — 4 vòng ghép đúng\n" + "=" * 68)
CAPTURED.clear()
r = client.post("/chat", json={"message": "Xin chào", "lang": "vi", "user_id": 1, "user_name": "Nam"}, headers=H)
ck("POST /chat → 200", r.status_code == 200, str(r.status_code))
data = r.json()
ck("trả answer", bool(data.get("answer")))
ck("trả model đã dùng", data.get("model") in ("qwen2.5:3b", "qwen2.5:7b"), str(data.get("model")))
ck("trả lang", data.get("lang") == "vi")

sys_msg = CAPTURED[-1]["messages"][0]
ck("chỉ có ĐÚNG 1 system message", sum(1 for m in CAPTURED[-1]["messages"] if m["role"] == "system") == 1)
ck("Ring 0 có trong system", "CRAZYTOP" in sys_msg["content"] or len(sys_msg["content"]) > 800)
ck("khoá ngôn ngữ VI", "Vietnamese" in sys_msg["content"])
ck("tên người dùng được chèn", "Nam" in sys_msg["content"])
_tools = CAPTURED[-1].get("tools", [])
ck("gửi kèm TOOL_SPECS", len(_tools) >= 9, str(len(_tools)))
ck("TOOL_SPECS có tool công việc", {"task_save", "task_list", "task_done"} <= {t.get("function", {}).get("name") for t in _tools})
ck("num_ctx = 4096", CAPTURED[-1]["options"]["num_ctx"] == 4096, str(CAPTURED[-1]["options"]))
ck("keep_alive = 30m", CAPTURED[-1].get("keep_alive") == "30m", str(CAPTURED[-1].get("keep_alive")))

# ngôn ngữ EN / ZH
for lang, needle in (("en", "English"), ("zh", "Chinese")):
    CAPTURED.clear()
    client.post("/chat", json={"message": "hi", "lang": lang, "user_id": 1}, headers=H)
    ck(f"khoá ngôn ngữ {lang.upper()}", needle in CAPTURED[-1]["messages"][0]["content"])

# lang rác → về vi
CAPTURED.clear()
client.post("/chat", json={"message": "hi", "lang": "fr", "user_id": 1}, headers=H)
ck("lang rác 'fr' → rơi về vi", "Vietnamese" in CAPTURED[-1]["messages"][0]["content"])

print("\n" + "=" * 68 + "\n3. Vòng lặp tool (Ring 2)\n" + "=" * 68)
MODE["m"] = "tool_once"
CALL_N["n"] = 0
CAPTURED.clear()
r = client.post("/chat", json={"message": "Tôi tên Nam", "lang": "vi", "user_id": 1}, headers=H)
ck("gọi tool xong vẫn trả lời → 200", r.status_code == 200)
d = r.json()
ck("có trace tool", len(d.get("trace", [])) >= 1, str(d.get("trace"))[:150])
ck("trace ghi tên tool note_save", any(t.get("tool") == "note_save" for t in d.get("trace", [])))
ck("tool chạy thành công", any(t.get("ok") for t in d.get("trace", [])))
ck("model được gọi lại sau tool", CALL_N["n"] >= 2, str(CALL_N["n"]))
roles = [m["role"] for m in CAPTURED[-1]["messages"]]
ck("messages có role 'tool'", "tool" in roles, str(roles))

print("\n" + "=" * 68 + "\n4. Chạm trần MAX_TOOL_ROUNDS = 3\n" + "=" * 68)
MODE["m"] = "tool_forever"
CALL_N["n"] = 0
r = client.post("/chat", json={"message": "lặp", "lang": "vi", "user_id": 1}, headers=H)
ck("không treo, trả 200", r.status_code == 200)
d = r.json()
ck("có cờ truncated", d.get("truncated") is True, str(d.get("truncated")))
ck("dừng đúng sau 3 lượt tool", len(d.get("trace", [])) == 3, f"({len(d.get('trace', []))} lượt)")
ck("tổng lượt gọi model ≤ 4", CALL_N["n"] <= 4, str(CALL_N["n"]))
MODE["m"] = "text"

print("\n" + "=" * 68 + "\n5. Định tuyến 3b / 7b\n" + "=" * 68)

from app.routing import pick_model  # noqa: E402

ck("việc nhẹ (caption) → 3b", pick_model("viết caption cho video này") == "qwen2.5:3b", pick_model("viết caption cho video này"))
ck("việc nhẹ (dịch) → 3b", pick_model("dịch sang tiếng Anh") == "qwen2.5:3b")
ck("việc nặng (phân tích) → 7b", pick_model("phân tích chiến thuật trận này") == "qwen2.5:7b")
ck("việc nặng (debug) → 7b", pick_model("debug lỗi này giúp tôi") == "qwen2.5:7b")
ck("câu rất dài → 7b", pick_model("x " * 600) == "qwen2.5:7b")
ck("câu ngắn mơ hồ → 3b", pick_model("chào") == "qwen2.5:3b")

print("\n" + "=" * 68 + "\n6. Auth Bearer\n" + "=" * 68)
r = client.post("/chat", json={"message": "hi", "lang": "vi", "user_id": 1})
ck("thiếu token → 401", r.status_code == 401, str(r.status_code))
r = client.post("/chat", json={"message": "hi", "lang": "vi", "user_id": 1}, headers={"Authorization": "Bearer sai"})
ck("token sai → 401", r.status_code == 401, str(r.status_code))
r = client.post("/chat", json={"message": "hi", "lang": "vi", "user_id": 1}, headers=H)
ck("token đúng → 200", r.status_code == 200, str(r.status_code))

print("\n" + "=" * 68 + "\n7. Memory API\n" + "=" * 68)
r = client.post("/memory/add", json={"user_id": 7, "text": "Thích Real Madrid", "kind": "pref", "tags": "sport"}, headers=H)
ck("POST /memory/add → 200", r.status_code == 200)
r = client.post("/memory/search", json={"user_id": 7, "query": "Real Madrid"}, headers=H)
ck("POST /memory/search tìm lại được", r.status_code == 200 and r.json().get("count", 0) >= 1, str(r.json())[:150])
r = client.post("/memory/search", json={"user_id": 999, "query": "Real Madrid"}, headers=H)
ck("user khác KHÔNG thấy memory", r.json().get("count", 0) == 0, str(r.json())[:120])
r = client.post("/memory/add", json={"user_id": 7, "text": "x"}, headers={"Authorization": "Bearer sai"})
ck("/memory/add chặn token sai", r.status_code == 401, str(r.status_code))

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
