# -*- coding: utf-8 -*-
"""Test GitHub + Google Drive (v2.3) — chạy KHÔNG cần mạng thật.

    python3 tests/test_links.py

Dựng 1 HTTP server nội bộ giả lập cả GitHub API và Drive API, rồi kiểm:
  G. GitHub   — parse link, đọc repo/cây/file, grep, lỗi 404
  H. Drive    — parse link, đọc Docs/Sheets/txt, liệt kê thư mục
  I. Link hub — dò link trong tin nhắn, gộp ngữ cảnh, link hỏng
  J. Tool+API — call_tool github_repo/gdrive_read, POST /link
"""
from __future__ import annotations

import base64
import io
import json
import os
import sys
import tempfile
import threading
import traceback
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

_TMP = tempfile.mkdtemp(prefix="_links_", dir=str(Path(__file__).resolve().parent))

# ------------------------------------------------------------------ dữ liệu giả
README = "# Crazytop\n\nBot Telegram chay tren VPS. Xem HUONG_DAN_CAP_NHAT.md.\n"
AI_FILE = "def answer(x):\n    return x  # MAGIC_TOKEN_42\n"
REQ = "fastapi==0.115.6\nhttpx==0.28.1\n"

FILES = {
    "README.md": README,
    "requirements.txt": REQ,
    "bot/ai.py": AI_FILE,
    "bot/handlers.py": "import ai\n",
    "docs/guide.md": "# Guide\nStep 1: cai dat\n",
}

DRIVE_DOC = "Bao cao quy 4\nDoanh thu: 120 trieu\n"
DRIVE_SHEET = "ten,so\nA,1\nB,2\n"
DRIVE_TXT = "noi dung file txt tren drive\n"


def _contents(path: str) -> list[dict]:
    prefix = path.strip("/")
    seen: dict[str, dict] = {}
    for full in FILES:
        if prefix and not full.startswith(prefix + "/"):
            continue
        rest = full[len(prefix) + 1:] if prefix else full
        if not rest:
            continue
        head, _, _tail = rest.partition("/")
        key = f"{prefix}/{head}" if prefix else head
        if head not in seen:
            seen[head] = {
                "name": head,
                "path": key,
                "type": "dir" if "/" in rest else "file",
                "size": 0 if "/" in rest else len(FILES[full]),
                "sha": "abc123def4",
            }
    return list(seen.values())


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_a):  # im lặng
        return

    def _send(self, code: int, body: bytes, ctype: str = "application/json") -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code: int = 200) -> None:
        self._send(code, json.dumps(obj).encode(), "application/json")

    def do_GET(self) -> None:  # noqa: N802
        u = urlparse(self.path)
        p, q = u.path, parse_qs(u.query)

        # ---------------- GitHub ----------------
        if p.startswith("/gh/repos/"):
            rest = p[len("/gh/repos/"):]
            if rest.endswith("/zipball"):
                repo = rest[: -len("/zipball")]
                buf = io.BytesIO()
                with zipfile.ZipFile(buf, "w") as z:
                    for name, text in FILES.items():
                        z.writestr(f"{repo.split('/')[-1]}-main/{name}", text)
                    z.writestr(f"{repo.split('/')[-1]}-main/node_modules/x.js", "SECRET_IGNORE")
                return self._send(200, buf.getvalue(), "application/zip")
            if "/git/trees/" in rest:
                repo = rest.split("/git/trees/")[0]
                if repo != "vnbewd/Crazytop":
                    return self._json({"message": "Not Found"}, 404)
                tree = [{"path": n, "type": "blob", "size": len(t)} for n, t in FILES.items()]
                tree.append({"path": "node_modules", "type": "tree"})
                tree.append({"path": "node_modules/x.js", "type": "blob", "size": 13})
                return self._json({"sha": "t", "tree": tree, "truncated": False})
            if "/contents/" in rest:
                repo, path = rest.split("/contents/", 1)
                if repo != "vnbewd/Crazytop":
                    return self._json({"message": "Not Found"}, 404)
                path = path.strip("/")
                if path in FILES:
                    raw = FILES[path]
                    return self._json({
                        "name": Path(path).name, "path": path, "type": "file",
                        "size": len(raw), "sha": "abc123def4",
                        "encoding": "base64",
                        "content": base64.b64encode(raw.encode()).decode(),
                        "html_url": f"https://github.com/{repo}/blob/main/{path}",
                    })
                if path == "" or any(f.startswith(path + "/") for f in FILES):
                    return self._json(_contents(path))
                return self._json({"message": "Not Found"}, 404)
            repo = rest
            if repo != "vnbewd/Crazytop":
                return self._json({"message": "Not Found"}, 404)
            return self._json({
                "full_name": repo, "description": "Bot Telegram noi bo",
                "default_branch": "main", "language": "Python",
                "stargazers_count": 12, "forks_count": 1, "private": False,
                "size": 120, "pushed_at": "2026-12-01T00:00:00Z",
                "html_url": f"https://github.com/{repo}", "license": {"spdx_id": "MIT"},
            })

        # ---------------- Drive API ----------------
        if p.startswith("/drive/v3/files"):
            tail = p[len("/drive/v3/files"):].strip("/")
            if tail.endswith("/export"):
                fid = tail.split("/")[0]
                mime = (q.get("mimeType") or [""])[0]
                if fid == "DOC0000000001":
                    return self._send(200, DRIVE_DOC.encode(), mime or "text/plain")
                if fid == "SHEET00000001":
                    return self._send(200, DRIVE_SHEET.encode(), "text/csv")
                return self._json({"error": {"message": "not found"}}, 404)
            if tail and "alt" in q:
                fid = tail
                if fid == "TXT0000000001":
                    return self._send(200, DRIVE_TXT.encode(), "text/plain")
                if fid == "IMG0000000001":
                    return self._send(200, b"\x89PNG\r\n\x1a\nfake", "image/png")
                return self._json({"error": {"message": "not found"}}, 404)
            if tail:                        # metadata
                fid = tail
                meta = {
                    "DOC0000000001": ("Bao cao Q4", "application/vnd.google-apps.document", 0),
                    "SHEET00000001": ("Bang so", "application/vnd.google-apps.spreadsheet", 0),
                    "TXT0000000001": ("note.txt", "text/plain", len(DRIVE_TXT)),
                    "IMG0000000001": ("anh.png", "image/png", 20),
                    "FOLDER0000001": ("Thu muc", "application/vnd.google-apps.folder", 0),
                    "DENY0000000001": ("private.pdf", "application/pdf", 100),
                }.get(fid)
                if not meta:
                    if fid == "DENY0000000001":
                        return self._json({"error": {"message": "Forbidden"}}, 403)
                    return self._json({"error": {"message": "not found"}}, 404)
                return self._json({
                    "id": fid, "name": meta[0], "mimeType": meta[1], "size": str(meta[2]),
                    "modifiedTime": "2026-12-10T00:00:00Z",
                    "webViewLink": f"https://drive.google.com/file/d/{fid}/view",
                })
            qstr = (q.get("q") or [""])[0]
            if "FOLDER0000001" in qstr:
                return self._json({"files": [
                    {"id": "DOC0000000001", "name": "Bao cao Q4",
                     "mimeType": "application/vnd.google-apps.document", "size": None},
                    {"id": "TXT0000000001", "name": "note.txt", "mimeType": "text/plain",
                     "size": str(len(DRIVE_TXT))},
                    {"id": "SUB00000000001", "name": "Sub",
                     "mimeType": "application/vnd.google-apps.folder", "size": None},
                ]})
            if "DENY0000000001" in qstr:
                return self._json({"error": {"message": "Forbidden"}}, 403)
            return self._json({"files": []})

        return self._json({"message": "not found"}, 404)


_srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
PORT = _srv.server_address[1]
threading.Thread(target=_srv.serve_forever, daemon=True).start()

# ------------------------------------------------------------------ env cho module
os.environ["GITHUB_API"] = f"http://127.0.0.1:{PORT}/gh"
os.environ["GITHUB_TOKEN"] = "test-token"
os.environ["GITHUB_MAX_TREE"] = "500"
os.environ["GDRIVE_API"] = f"http://127.0.0.1:{PORT}/drive/v3"
os.environ["GDRIVE_API_KEY"] = "test-key"
os.environ["GDRIVE_DOCS"] = f"http://127.0.0.1:{PORT}/docs"
os.environ["GDRIVE_DL"] = f"http://127.0.0.1:{PORT}/dl"
os.environ["CRAZYTOP_WORKDIR"] = _TMP
os.environ.setdefault("MEMORY_DB", os.path.join(_TMP, "memory.sqlite3"))
os.environ.setdefault("BOT_DB", os.path.join(_TMP, "bot.sqlite3"))

import asyncio  # noqa: E402

from app import gdrive, github, links  # noqa: E402
from app import tools as tools_mod  # noqa: E402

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


def section(title: str) -> None:
    print(f"\n{'=' * 68}\n{title}\n{'=' * 68}")


def run(coro):
    return asyncio.run(coro)


def test_github() -> None:
    section("G. GITHUB — link, cây thư mục, đọc file, grep")

    t = github.parse_target("https://github.com/vnbewd/Crazytop")
    ck("parse link repo trần", t["repo"] == "vnbewd/Crazytop" and t["kind"] == "repo", str(t))

    t = github.parse_target("github.com/vnbewd/Crazytop/tree/main/bot")
    ck("parse link /tree/main/bot", t["repo"] == "vnbewd/Crazytop" and t["ref"] == "main"
       and t["path"] == "bot", str(t))

    t = github.parse_target("https://github.com/vnbewd/Crazytop/blob/main/bot/ai.py")
    ck("parse link /blob/.../ai.py", t["kind"] == "file" and t["path"] == "bot/ai.py", str(t))

    t = github.parse_target("git@github.com:vnbewd/Crazytop.git")
    ck("parse git@", t["repo"] == "vnbewd/Crazytop", str(t))

    t = github.parse_target("vnbewd/Crazytop")
    ck("parse owner/repo trần", t["repo"] == "vnbewd/Crazytop", str(t))

    meta = run(github.repo_meta("vnbewd/Crazytop"))
    ck("repo_meta: default_branch", meta["default_branch"] == "main", str(meta)[:120])
    ck("repo_meta: private=False", meta["private"] is False)

    d = run(github.list_dir("vnbewd/Crazytop"))
    names = [e["name"] for e in d["entries"]]
    ck("list_dir gốc có README.md", "README.md" in names, str(names))
    ck("list_dir gốc có bot/ (dir)", any(e["name"] == "bot" and e["type"] == "dir" for e in d["entries"]))

    r = run(github.read_file("vnbewd/Crazytop", "bot/ai.py"))
    ck("read_file trả text", r["ok"] and r["kind"] == "text" and "MAGIC_TOKEN_42" in r["text"],
       str(r)[:150])

    g = run(github.digest("vnbewd/Crazytop"))
    ck("digest ok", g["ok"] is True, str(g.get("error")))
    ck("digest có README trong files_read", "README.md" in g["files_read"], str(g["files_read"]))
    ck("digest nội dung README", "Crazytop" in g["text"])
    ck("digest bỏ node_modules khỏi cây", all("node_modules" not in (e.get("path") or "")
                                             for e in g["entries"]))

    g2 = run(github.digest("vnbewd/Crazytop", path="bot"))
    ck("digest thư mục con bot/", g2["ok"] and "bot/ai.py" in g2["files_read"],
       str(g2.get("files_read")))

    g3 = run(github.digest("vnbewd/Crazytop", path="bot/ai.py"))
    ck("digest trỏ đúng 1 file", g3["ok"] and g3["mode"] == "file" and "MAGIC_TOKEN_42" in g3["text"],
       str(g3)[:150])

    e = run(github.digest("vnbewd/KhongCo"))
    ck("repo không tồn tại → ok False", e["ok"] is False and "Không tìm thấy" in e["error"],
       str(e)[:150])

    gr = run(github.grep("vnbewd/Crazytop", "MAGIC_TOKEN_42"))
    ck("grep tìm thấy trong bot/ai.py", gr["ok"] and gr["count"] == 1
       and gr["hits"][0]["path"] == "bot/ai.py", str(gr)[:200])
    ck("grep bỏ qua node_modules", all("node_modules" not in h["path"] for h in gr["hits"]))

    gr2 = run(github.grep("vnbewd/Crazytop", "SECRET_IGNORE"))
    ck("grep không thấy file trong node_modules", gr2["ok"] and gr2["count"] == 0, str(gr2)[:150])

    ck("status: có token", github.status()["configured"] is True)


def test_drive() -> None:
    section("H. GOOGLE DRIVE — link, Docs, Sheets, txt, thư mục")

    cases = [
        ("https://drive.google.com/file/d/FILE0000000001/view", "file", "FILE0000000001"),
        ("https://drive.google.com/drive/folders/FOLDER0000001?usp=sharing", "folder", "FOLDER0000001"),
        ("https://docs.google.com/document/d/DOC0000000001/edit", "doc", "DOC0000000001"),
        ("https://docs.google.com/spreadsheets/d/SHEET00000001/edit#gid=0", "sheet", "SHEET00000001"),
        ("https://docs.google.com/presentation/d/SLIDE00000001/edit", "slide", "SLIDE00000001"),
        ("https://drive.google.com/open?id=TXT0000000001", "file", "TXT0000000001"),
        ("TXT0000000001", "file", "TXT0000000001"),
    ]
    for url, kind, fid in cases:
        p = gdrive.parse_link(url)
        ck(f"parse {url[:46]}…", p["kind"] == kind and p["id"] == fid, str(p))

    ck("parse link rác", gdrive.parse_link("https://example.com/abc")["kind"] == "unknown")

    r = run(gdrive.read("https://docs.google.com/document/d/DOC0000000001/edit"))
    ck("đọc Google Docs ra text", r["ok"] and "Doanh thu" in r["text"], str(r)[:160])
    ck("Docs trả đúng tên", r.get("name") == "Bao cao Q4", str(r.get("name")))

    r = run(gdrive.read("https://docs.google.com/spreadsheets/d/SHEET00000001/edit"))
    ck("đọc Sheets ra CSV", r["ok"] and "A,1" in r["text"], str(r)[:160])

    r = run(gdrive.read("https://drive.google.com/file/d/TXT0000000001/view"))
    ck("đọc file txt", r["ok"] and "noi dung file txt" in r["text"], str(r)[:200])

    r = run(gdrive.read("https://drive.google.com/file/d/IMG0000000001/view"))
    ck("file ảnh → kind=image + path tồn tại", r["ok"] and r["kind"] == "image"
       and Path(r["path"]).exists(), str(r)[:200])

    r = run(gdrive.read("https://drive.google.com/drive/folders/FOLDER0000001"))
    ck("liệt kê thư mục", r["ok"] and r["count"] == 3, str(r)[:200])
    ck("thư mục phân loại folder/google/file",
       [e["type"] for e in r["entries"]] == ["google", "file", "folder"],
       str([e["type"] for e in r["entries"]]))

    r = run(gdrive.read("https://drive.google.com/file/d/DENY0000000001/view"))
    ck("file không có quyền → lỗi rõ ràng", r["ok"] is False and ("quyền" in r["error"].lower()
                                                                 or "từ chối" in r["error"].lower()),
       str(r)[:160])

    ck("status: mode api_key", gdrive.status()["mode"] == "api_key")


def test_links() -> None:
    section("I. LINK HUB — dò link, gộp ngữ cảnh")

    msg = ("xem repo https://github.com/vnbewd/Crazytop giúp mình, "
           "và file này https://docs.google.com/document/d/DOC0000000001/edit")
    found = links.detect(msg)
    ck("dò được 2 link", len(found) == 2, str(found))
    ck("link 1 là github", found[0]["kind"] == "github")
    ck("link 2 là drive", found[1]["kind"] == "drive")

    ck("dò owner/repo trần", links.detect("đọc giúp vnbewd/Crazytop")[0]["kind"] == "github")

    dup = links.detect("https://github.com/vnbewd/Crazytop và https://github.com/vnbewd/Crazytop")
    ck("khử trùng link", len(dup) == 1, str(dup))

    ck("không có link → rỗng", links.detect("hôm nay trời đẹp") == [])

    q = links.strip_links(msg)
    ck("bỏ link khỏi câu hỏi", "github.com" not in q and "docs.google" not in q, q)

    ctx = run(links.build_context(msg))
    ck("build_context ok", ctx["ok"] is True, str(ctx)[:200])
    ck("có 2 nguồn", len(ctx["sources"]) == 2, str(ctx["sources"]))
    ck("khối github có README", any("Crazytop" in b for b in ctx["blocks"]))
    ck("khối drive có doanh thu", any("Doanh thu" in b for b in ctx["blocks"]))
    ck("không lỗi", ctx["errors"] == [], str(ctx["errors"]))

    ctx2 = run(links.build_context("repo này sao https://github.com/vnbewd/KhongCo"))
    ck("link hỏng → có errors, không có block", ctx2["ok"] is False and ctx2["errors"], str(ctx2)[:200])


def test_tools_and_api() -> None:
    section("J. TOOL + POST /link")

    names = [s["function"]["name"] for s in tools_mod.TOOL_SPECS]
    for need in ("github_repo", "github_read", "github_grep", "gdrive_read", "gdrive_list"):
        ck(f"có tool {need}", need in names)

    spec = next(s for s in tools_mod.TOOL_SPECS if s["function"]["name"] == "github_repo")
    props = spec["function"]["parameters"]["properties"]
    ck("github_repo dùng repo/path, không phải path máy",
       "repo" in props and "path" in props, str(list(props)))

    spec = next(s for s in tools_mod.TOOL_SPECS if s["function"]["name"] == "gdrive_read")
    ck("gdrive_read nhận link", "link" in spec["function"]["parameters"]["properties"])

    r = run(tools_mod.call_tool("github_repo", {"repo": "vnbewd/Crazytop"}))
    ck("call_tool github_repo", r["ok"] and "Crazytop" in r["text"], str(r)[:150])

    r = run(tools_mod.call_tool("github_read", {"repo": "vnbewd/Crazytop", "path": "bot/ai.py"}))
    ck("call_tool github_read", r["ok"] and "MAGIC_TOKEN_42" in r["content"], str(r)[:150])

    r = run(tools_mod.call_tool("gdrive_read", {"link": "https://docs.google.com/document/d/DOC0000000001/edit"}))
    ck("call_tool gdrive_read theo link", r["ok"] and "Doanh thu" in r["text"], str(r)[:150])

    r = run(tools_mod.call_tool("gdrive_list", {"link": "https://drive.google.com/drive/folders/FOLDER0000001"}))
    ck("call_tool gdrive_list", r["ok"] and r["count"] == 3, str(r)[:150])

    r = run(tools_mod.call_tool("gdrive_list", {"link": "https://drive.google.com/file/d/TXT0000000001/view"}))
    ck("gdrive_list từ chối link file", r["ok"] is False and "thư mục" in r["error"], str(r)[:120])

    # ---- endpoint /link với model giả ----
    try:
        from fastapi.testclient import TestClient  # type: ignore

        from app import server as srv

        async def fake_text(system: str, user: str) -> str:
            assert "NGUỒN" in user
            return "Repo Crazytop: bot Telegram, có README.md và bot/ai.py."

        srv._ollama_text = fake_text          # type: ignore[assignment]
        client = TestClient(srv.app)

        res = client.post("/link", json={"text": "repo này là gì https://github.com/vnbewd/Crazytop",
                                         "lang": "vi"})
        ck("POST /link 200", res.status_code == 200, str(res.status_code))
        data = res.json()
        ck("/link trả answer", data.get("ok") and "repo crazytop" in data.get("answer", "").lower(),
           str(data)[:200])
        ck("/link trả sources", len(data.get("sources") or []) == 1, str(data.get("sources")))

        res2 = client.post("/link", json={"text": "https://docs.google.com/document/d/DOC0000000001/edit",
                                          "lang": "vi", "question": "tài liệu nói gì"})
        ck("/link với Docs", res2.json().get("ok") is True, str(res2.json())[:150])

        res3 = client.post("/link", json={"text": "không có link nào", "lang": "vi"})
        ck("/link không link → no_link", res3.json().get("error") == "no_link", str(res3.json())[:120])

        res4 = client.post("/link", json={"text": "https://github.com/vnbewd/KhongCo", "lang": "vi"})
        d4 = res4.json()
        ck("/link repo hỏng vẫn trả ok+errors",
           d4.get("ok") is True and d4.get("errors"), str(d4)[:200])

        res5 = client.get("/github/status")
        ck("GET /github/status", res5.json().get("ok") is True)
        res6 = client.get("/drive/status")
        ck("GET /drive/status", res6.json().get("ok") is True)
    except ImportError as e:  # pragma: no cover
        ck(f"TestClient khả dụng ({e})", False)

    # ---- luồng bot: tin nhắn có link thì gọi ai.link ----
    try:
        from bot import ai as bot_ai

        called = {"link": 0, "chat": 0}

        def fake_link(text, lang, user_id=0, user_name=""):
            called["link"] += 1
            return {"ok": True, "answer": "REPO OK", "sources": [], "errors": []}

        def fake_chat(**kw):
            called["chat"] += 1
            return {"ok": True, "answer": "CHAT OK"}

        bot_ai.link = fake_link       # type: ignore[assignment]
        bot_ai.chat = fake_chat       # type: ignore[assignment]

        from bot import handlers

        class _U:
            id = 1
            first_name = "An"
            username = "an"

        class _M:
            def __init__(self, text):
                self.text = text
                self.from_user = _U()
                self.chat = type("C", (), {"id": 1, "type": "private"})()

        sent: list[str] = []
        handlers.rate_ok = lambda uid: True              # type: ignore[assignment]
        handlers.repo.spend = lambda *a, **k: True        # type: ignore[assignment]
        handlers.repo.bump_msg_count = lambda *a, **k: None  # type: ignore[assignment]
        handlers.repo.try_validate_invite = lambda *a, **k: (None, False)  # type: ignore[assignment]
        handlers.repo.add_message = lambda *a, **k: None  # type: ignore[assignment]

        class _Bot:
            def send_chat_action(self, *a, **k):
                return None

            def reply_to(self, m, text, **k):
                sent.append(text)

            def send_message(self, *a, **k):
                return None

        handlers.send_long = lambda bot, chat_id, text, **k: sent.append(text)  # type: ignore[assignment]

        handlers._answer_with_ai(_Bot(), _M("xem repo https://github.com/vnbewd/Crazytop"), "vi", False)
        ck("bot dùng luồng link", called["link"] == 1 and called["chat"] == 0, str(called))
        ck("bot gửi câu trả lời link", "REPO OK" in sent, str(sent))

        handlers._answer_with_ai(_Bot(), _M("chào bạn"), "vi", False)
        ck("tin thường vẫn đi luồng chat", called["chat"] == 1, str(called))
    except Exception:  # noqa: BLE001
        ck("luồng bot link", False, traceback.format_exc()[-400:])


def main() -> int:
    print("\nCRAZYTOP v2.3 — TEST GITHUB + GOOGLE DRIVE + LINK")
    try:
        test_github()
        test_drive()
        test_links()
        test_tools_and_api()
    except Exception:  # noqa: BLE001
        print(traceback.format_exc())
        print("KẾT QUẢ: 0/0 — HỎNG")
        return 1
    total = PASS + FAIL
    print(f"\nKẾT QUẢ: {PASS}/{total} pass")
    if FAILED:
        print("Hỏng:")
        for f in FAILED:
            print("  -", f)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
