"""Ring 3 — bộ nhớ dài hạn (memory) cho CRAZYTOP.

3 lớp:
  1. facts/prefs/projects/decisions/notes  — sự thật bền, do model hoặc người dùng ghi
  2. FTS5                                  — tìm theo từ khoá, nhanh, không cần GPU
  3. log                                  — lịch sử tra cứu/hành động (để sau này lọc trùng)

Vì sao không vector DB ngay: FTS5 đủ tốt cho <100k ghi chú, chạy 0 đồng, không thêm
dependency. Khi nào FTS trả về kết quả kém (đo bằng cách bạn thấy nó không nhớ đúng)
thì bật MEMORY_EMBED=1 để thêm lớp cosine (xem hàm embed_search bên dưới).

Nguyên tắc: mọi hàm đều nhận user_id. Không có user_id thì không đọc, không ghi.
"""
from __future__ import annotations

import contextvars
import json
import os
import re
import sqlite3
import threading
import time
import unicodedata
from pathlib import Path

# Dòng rỗng trong .env ("MEMORY_DB=") = chưa đặt → dùng mặc định ./data/memory.sqlite3
MEM_DB_RAW = os.getenv("MEMORY_DB") or ""
WORKDIR_RAW = os.getenv("CRAZYTOP_WORKDIR") or "./data"
DB_PATH = Path(MEM_DB_RAW or os.path.join(WORKDIR_RAW, "memory.sqlite3"))
MAX_CHARS = int(os.getenv("MEMORY_MAX_CHARS", "2000"))
DEDUPE_RATIO = float(os.getenv("MEMORY_DEDUPE_RATIO", "0.92"))

# user_id của lượt đang xử lý — server set trước khi gọi tool note_save/note_search
current_user: contextvars.ContextVar[int] = contextvars.ContextVar("current_user", default=0)
# chat_id + ngôn ngữ của lượt đang xử lý — để tool hẹn giờ biết trả lời vào đâu, bằng tiếng nào
current_chat: contextvars.ContextVar[int] = contextvars.ContextVar("current_chat", default=0)
current_lang: contextvars.ContextVar[str] = contextvars.ContextVar("current_lang", default="vi")

_lock = threading.Lock()
_con: sqlite3.Connection | None = None

KINDS = ("fact", "pref", "project", "decision", "note")


def con() -> sqlite3.Connection:
    global _con
    with _lock:
        if _con is None:
            DB_PATH.parent.mkdir(parents=True, exist_ok=True)
            _con = sqlite3.connect(DB_PATH, check_same_thread=False)
            _con.execute("PRAGMA journal_mode=WAL")
            _con.executescript(
                """
                CREATE TABLE IF NOT EXISTS memory (
                    id        INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id   BIGINT  NOT NULL,
                    kind      TEXT    NOT NULL DEFAULT 'note',
                    text      TEXT    NOT NULL,
                    tags      TEXT    DEFAULT '',
                    norm      TEXT    DEFAULT '',
                    created   TEXT    DEFAULT (datetime('now')),
                    used_at   TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_mem_user ON memory(user_id, kind);
                CREATE VIRTUAL TABLE IF NOT EXISTS memory_fts
                    USING fts5(text, tags, content='memory', content_rowid='id',
                               tokenize='unicode61 remove_diacritics 2');
                CREATE TRIGGER IF NOT EXISTS mem_ai AFTER INSERT ON memory BEGIN
                    INSERT INTO memory_fts(rowid, text, tags) VALUES (new.id, new.text, new.tags);
                END;
                CREATE TRIGGER IF NOT EXISTS mem_ad AFTER DELETE ON memory BEGIN
                    INSERT INTO memory_fts(memory_fts, rowid, text, tags)
                    VALUES('delete', old.id, old.text, old.tags);
                END;
                CREATE TRIGGER IF NOT EXISTS mem_au AFTER UPDATE ON memory BEGIN
                    INSERT INTO memory_fts(memory_fts, rowid, text, tags)
                    VALUES('delete', old.id, old.text, old.tags);
                    INSERT INTO memory_fts(rowid, text, tags) VALUES (new.id, new.text, new.tags);
                END;
                CREATE TABLE IF NOT EXISTS memory_log (
                    id      INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id BIGINT,
                    action  TEXT,
                    detail  TEXT,
                    ts      TEXT DEFAULT (datetime('now'))
                );
                -- v3.1: việc đang làm dở (worklog). Khác "memory" ở chỗ có trạng thái
                -- và được nạp vào prompt MỌI lượt, để model không hỏi lại "đang làm gì".
                CREATE TABLE IF NOT EXISTS work (
                    id      INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id BIGINT NOT NULL,
                    title   TEXT   NOT NULL,
                    status  TEXT   NOT NULL DEFAULT 'open',
                    detail  TEXT   DEFAULT '',
                    created TEXT   DEFAULT (datetime('now')),
                    updated TEXT   DEFAULT (datetime('now'))
                );
                CREATE INDEX IF NOT EXISTS idx_work_user ON work(user_id, status, id);
                """
            )
            _con.commit()
    return _con


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").strip().lower())


def _similar(a: str, b: str) -> float:
    """Jaccard trên tập từ — đủ để chặn lưu trùng, không cần thư viện."""
    A, B = set(_norm(a).split()), set(_norm(b).split())
    if not A or not B:
        return 0.0
    return len(A & B) / len(A | B)


def add(text: str, kind: str = "note", tags: str = "", user_id: int | None = None) -> dict:
    uid = user_id if user_id is not None else current_user.get()
    text = (text or "").strip()
    if not uid:
        return {"ok": False, "error": "thiếu user_id"}
    if not text:
        return {"ok": False, "error": "nội dung rỗng"}
    if kind not in KINDS:
        kind = "note"
    text = text[:MAX_CHARS]

    c = con()
    # chống trùng: so với 40 bản ghi gần nhất cùng user
    rows = c.execute(
        "SELECT id, text FROM memory WHERE user_id=? ORDER BY id DESC LIMIT 40", (uid,)
    ).fetchall()
    for rid, old in rows:
        if _similar(text, old) >= DEDUPE_RATIO:
            c.execute("UPDATE memory SET used_at=datetime('now') WHERE id=?", (rid,))
            c.commit()
            return {"ok": True, "deduped": True, "id": rid}

    cur = c.execute(
        "INSERT INTO memory(user_id, kind, text, tags, norm) VALUES (?,?,?,?,?)",
        (uid, kind, text, tags or "", _norm(text)),
    )
    c.commit()
    return {"ok": True, "id": cur.lastrowid, "kind": kind}


def search(query: str, user_id: int | None = None, limit: int = 8) -> dict:
    uid = user_id if user_id is not None else current_user.get()
    if not uid:
        return {"ok": False, "error": "thiếu user_id"}
    q = (query or "").strip()
    if not q:
        return {"ok": False, "error": "truy vấn rỗng"}
    c = con()
    items: list[dict] = []
    try:
        # FTS5 + lọc user (không join thẳng được vì fts là contentless-external)
        rows = c.execute(
            """
            SELECT m.id, m.kind, m.text, m.tags, m.created
            FROM memory_fts f JOIN memory m ON m.id = f.rowid
            WHERE memory_fts MATCH ? AND m.user_id = ?
            ORDER BY rank LIMIT ?
            """,
            (_fts_query(q), uid, limit),
        ).fetchall()
        items = [
            {"id": r[0], "kind": r[1], "text": r[2], "tags": r[3], "created": r[4]} for r in rows
        ]
    except sqlite3.OperationalError:
        items = []

    if not items:  # fallback LIKE — người dùng gõ câu dài, FTS không khớp
        like = f"%{q}%"
        rows = c.execute(
            "SELECT id, kind, text, tags, created FROM memory "
            "WHERE user_id=? AND (text LIKE ? OR tags LIKE ?) ORDER BY id DESC LIMIT ?",
            (uid, like, like, limit),
        ).fetchall()
        items = [{"id": r[0], "kind": r[1], "text": r[2], "tags": r[3], "created": r[4]} for r in rows]

    if items:
        c.executemany("UPDATE memory SET used_at=datetime('now') WHERE id=?", [(i["id"],) for i in items])
        c.commit()
    return {"ok": True, "count": len(items), "results": items}


def _fts_query(q: str) -> str:
    """Bọc mỗi từ trong ngoặc kép để tránh cú pháp FTS gây lỗi."""
    words = [w for w in re.findall(r"\w+", q, re.UNICODE) if len(w) > 1]
    if not words:
        return '""'
    return " OR ".join(f'"{w}"' for w in words[:8])


def recent(user_id: int | None = None, limit: int = 5, kinds: tuple[str, ...] = ()) -> list[dict]:
    uid = user_id if user_id is not None else current_user.get()
    if not uid:
        return []
    c = con()
    sql = "SELECT id, kind, text, tags, created FROM memory WHERE user_id=?"
    args: list = [uid]
    if kinds:
        sql += f" AND kind IN ({','.join('?' * len(kinds))})"
        args += list(kinds)
    sql += " ORDER BY id DESC LIMIT ?"
    args.append(limit)
    return [
        {"id": r[0], "kind": r[1], "text": r[2], "tags": r[3], "created": r[4]}
        for r in c.execute(sql, args).fetchall()
    ]


# ---------------------------------------------------------------- worklog (v3.1)

TASK_STATUS = ("open", "doing", "waiting", "done", "dropped")


def task_save(title: str, detail: str = "", status: str = "open", user_id: int | None = None) -> dict:
    """Ghi/cập nhật 1 việc đang làm. Cùng user + cùng title (đã chuẩn hoá) thì update."""
    uid = user_id if user_id is not None else current_user.get()
    title = (title or "").strip()[:200]
    if not uid:
        return {"ok": False, "error": "thiếu user_id"}
    if not title:
        return {"ok": False, "error": "thiếu tiêu đề việc"}
    if status not in TASK_STATUS:
        status = "open"
    c = con()
    row = c.execute(
        "SELECT id FROM work WHERE user_id=? AND lower(title)=lower(?) LIMIT 1", (uid, title)
    ).fetchone()
    if row:
        c.execute(
            "UPDATE work SET status=?, detail=?, updated=datetime('now') WHERE id=?",
            (status, (detail or "")[:MAX_CHARS], row[0]),
        )
        c.commit()
        return {"ok": True, "id": row[0], "updated": True, "status": status}
    cur = c.execute(
        "INSERT INTO work(user_id, title, status, detail) VALUES (?,?,?,?)",
        (uid, title, status, (detail or "")[:MAX_CHARS]),
    )
    c.commit()
    return {"ok": True, "id": cur.lastrowid, "created": True, "status": status}


def task_list(user_id: int | None = None, limit: int = 12, include_done: bool = False) -> dict:
    uid = user_id if user_id is not None else current_user.get()
    if not uid:
        return {"ok": False, "error": "thiếu user_id", "tasks": []}
    c = con()
    sql = "SELECT id, title, status, detail, created, updated FROM work WHERE user_id=?"
    args: list = [uid]
    if not include_done:
        sql += " AND status NOT IN ('done','dropped')"
    sql += " ORDER BY updated DESC, id DESC LIMIT ?"
    args.append(limit)
    rows = c.execute(sql, args).fetchall()
    return {
        "ok": True,
        "count": len(rows),
        "tasks": [
            {
                "id": r[0], "title": r[1], "status": r[2], "detail": r[3],
                "created": r[4], "updated": r[5],
            }
            for r in rows
        ],
    }


def task_done(task_id_or_title: str, user_id: int | None = None) -> dict:
    """Đóng việc theo id (số) hoặc theo tiêu đề gần đúng."""
    uid = user_id if user_id is not None else current_user.get()
    if not uid:
        return {"ok": False, "error": "thiếu user_id"}
    key = (task_id_or_title or "").strip()
    if not key:
        return {"ok": False, "error": "thiếu id/tiêu đề"}
    c = con()
    if key.isdigit():
        cur = c.execute(
            "UPDATE work SET status='done', updated=datetime('now') "
            "WHERE id=? AND user_id=? AND status!='done'",
            (int(key), uid),
        )
        c.commit()
        return {"ok": cur.rowcount > 0, "id": int(key)}
    rows = c.execute(
        "SELECT id, title FROM work WHERE user_id=? AND status NOT IN ('done','dropped') "
        "ORDER BY updated DESC LIMIT 20",
        (uid,),
    ).fetchall()
    best, score = None, 0.0
    for rid, title in rows:
        s = _similar(key, title)
        if s > score:
            best, score = rid, s
    if not best or score < 0.34:
        return {"ok": False, "error": "không tìm thấy việc khớp", "candidates": [r[1] for r in rows[:5]]}
    c.execute("UPDATE work SET status='done', updated=datetime('now') WHERE id=?", (best,))
    c.commit()
    return {"ok": True, "id": best, "matched": score}


def work_block(user_id: int | None = None, limit: int = 6) -> str:
    """Khối 'VIỆC ĐANG DỞ' nạp mọi lượt — chữa bệnh 'AI không nhớ đang làm gì'."""
    uid = user_id if user_id is not None else current_user.get()
    if not uid:
        return ""
    items = task_list(uid, limit=limit).get("tasks", [])
    if not items:
        return ""
    label = {"open": "mới", "doing": "đang làm", "waiting": "chờ", "done": "xong", "dropped": "bỏ"}
    lines = []
    for it in items:
        line = f"- #{it['id']} [{label.get(it['status'], it['status'])}] {it['title']}"
        if it.get("detail"):
            line += f" — {it['detail'][:160]}"
        line += f" (cập nhật {it['updated']})"
        lines.append(line)
    return (
        "## VIỆC ĐANG DỞ CỦA NGƯỜI DÙNG NÀY (bạn đã làm hoặc đang phối hợp — nối tiếp, "
        "đừng hỏi lại 'đang làm gì'):\n" + "\n".join(lines)
    )


def _ascii(s: str) -> str:
    """Bỏ dấu tiếng Việt để so từ khoá kiểu 'nho' khớp 'nhớ'."""
    s = (s or "").lower().replace("đ", "d")
    return "".join(ch for ch in unicodedata.normalize("NFD", s) if unicodedata.category(ch) != "Mn")


_RECALL_HINTS = (
    "nho", "tiep", "hom qua", "luc nay", "luc truoc", "cai do", "cai nay", "vu ",
    "dang lam", "lam den dau", "toi dau", "do dang", "con gi", "truoc do", "ban nãy",
    "remember", "continue", "last time", "where were we", "what were we",
)


def _is_recall(message: str) -> bool:
    a = _ascii(message)
    return any(h in a for h in _RECALL_HINTS)


def recent_turns(user_id: int | None = None, limit: int = 10) -> list[dict]:
    """Lịch sử hội thoại ĐÃ LƯU (qua được nhiều phiên), lấy từ memory_log.

    Bot đã lưu tin nhắn trong DB riêng, nhưng chỉ 12 lượt gần nhất và không dùng
    khi thiếu user_id. Lớp này để 'nhớ việc hôm qua' hoạt động cả khi bot restart.
    """
    uid = user_id if user_id is not None else current_user.get()
    if not uid:
        return []
    c = con()
    rows = c.execute(
        "SELECT action, detail, ts FROM memory_log WHERE user_id=? AND action IN ('chat','reply') "
        "ORDER BY id DESC LIMIT ?",
        (uid, limit * 2),
    ).fetchall()
    out: list[dict] = []
    for action, detail, ts in rows:
        detail = (detail or "").strip()
        if not detail:
            continue
        out.append({"role": "user" if action == "chat" else "assistant", "text": detail[:300], "ts": ts})
    out.reverse()
    return out


def context_block(message: str, user_id: int | None = None, max_chars: int = 2000) -> str:
    """Khối chữ để nhét vào system prompt: ghim (pref/project/decision) + khớp câu hỏi.

    v3.1 thêm 2 thứ để chữa 'AI không nhớ việc':
      - Khi câu hỏi là câu gợi nhớ ("nhớ không", "tiếp đi", "hôm qua"...) thì nạp
        thêm các lượt trao đổi gần nhất đã lưu → trả lời được việc của phiên trước.
      - Khi FTS không khớp gì (câu ngắn, đại từ) cũng nạp lượt gần nhất thay vì
        trả rỗng.
    """
    uid = user_id if user_id is not None else current_user.get()
    if not uid:
        return ""
    pinned = recent(uid, limit=6, kinds=("pref", "project", "decision"))
    hit = search(message, uid, limit=7).get("results", []) if message else []

    seen, lines = set(), []
    for item in pinned + hit:
        if item["id"] in seen:
            continue
        seen.add(item["id"])
        lines.append(f"- [{item['kind']}] {item['text']} ({item['created']})")
        if sum(len(x) for x in lines) > max_chars:
            break

    need_recall = _is_recall(message) or not hit
    turns: list[str] = []
    if need_recall:
        for t in recent_turns(uid, limit=8):
            who = "người dùng" if t["role"] == "user" else "bạn"
            turns.append(f"- {who}: {t['text']}")
        if turns:
            lines.append("\nGẦN ĐÂY ĐÃ TRAO ĐỔI (để nối tiếp, không nhắc lại máy móc):")
            lines.extend(turns)

    if not lines:
        return ""
    head = "Dữ kiện đã lưu về người dùng này (dùng khi liên quan, đừng nhắc lại máy móc):\n"
    return head + "\n".join(lines)



def wipe(user_id: int) -> int:
    uid = user_id or 0
    if not uid:
        return 0
    c = con()
    n = c.execute("SELECT COUNT(*) FROM memory WHERE user_id=?", (uid,)).fetchone()[0]
    c.execute("DELETE FROM memory WHERE user_id=?", (uid,))
    c.execute("INSERT INTO memory_log(user_id, action, detail) VALUES (?,?,?)", (uid, "wipe", f"{n} rows"))
    c.commit()
    return n


def stats(user_id: int | None = None) -> dict:
    uid = user_id if user_id is not None else current_user.get()
    c = con()
    if uid:
        rows = c.execute("SELECT kind, COUNT(*) FROM memory WHERE user_id=? GROUP BY kind", (uid,)).fetchall()
    else:
        rows = c.execute("SELECT kind, COUNT(*) FROM memory GROUP BY kind").fetchall()
    return dict(rows)


def log(action: str, detail: str = "", user_id: int | None = None) -> None:
    try:
        uid = user_id if user_id is not None else current_user.get()
        c = con()
        c.execute(
            "INSERT INTO memory_log(user_id, action, detail) VALUES (?,?,?)", (uid or 0, action, detail[:500])
        )
        c.commit()
    except Exception:  # log không bao giờ được làm sập request
        pass


def embed_search(query: str, user_id: int, limit: int = 5) -> list[dict]:
    """Lớp nâng cấp (chưa bật mặc định): cắm embedding qua Ollama /api/embeddings.

    Cách bật: set MEMORY_EMBED=1 + MEMORY_EMBED_MODEL=nomic-embed-text, thêm cột
    embedding TEXT vào memory, và ghi vector khi add(). Hiện để trống có chủ đích —
    FTS5 đủ dùng ở giai đoạn này, thêm vector chỉ làm chậm mà chưa chắc tốt hơn.
    """
    return []
