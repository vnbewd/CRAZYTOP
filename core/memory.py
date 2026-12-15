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
from pathlib import Path

DB_PATH = Path(os.getenv("MEMORY_DB", os.path.join(os.getenv("CRAZYTOP_WORKDIR", "./data"), "memory.sqlite3")))
MAX_CHARS = int(os.getenv("MEMORY_MAX_CHARS", "2000"))
DEDUPE_RATIO = float(os.getenv("MEMORY_DEDUPE_RATIO", "0.92"))

# user_id của lượt đang xử lý — server set trước khi gọi tool note_save/note_search
current_user: contextvars.ContextVar[int] = contextvars.ContextVar("current_user", default=0)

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


def context_block(message: str, user_id: int | None = None, max_chars: int = 1800) -> str:
    """Khối chữ để nhét vào system prompt: ghim (pref/project/decision) + khớp câu hỏi."""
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
    if not lines:
        return ""
    return "Dữ kiện đã lưu về người dùng này (dùng khi liên quan, đừng nhắc lại máy móc):\n" + "\n".join(lines)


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
