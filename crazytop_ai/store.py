"""Lưu trữ: hội thoại, thống kê provider, trạng thái sức khoẻ.

Một chỗ duy nhất giữ lịch sử -> mọi provider đọc cùng một context.
Bật WAL + busy_timeout để không còn "database is locked" khi handler bot
và cron chạy cùng lúc (lỗi cũ của bản SQLite mặc định).
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Iterable

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    id          TEXT PRIMARY KEY,
    title       TEXT DEFAULT '',
    created_at  REAL NOT NULL,
    updated_at  REAL NOT NULL,
    meta        TEXT DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS messages (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id  TEXT NOT NULL,
    role        TEXT NOT NULL,
    content     TEXT NOT NULL,
    provider    TEXT DEFAULT '',
    model       TEXT DEFAULT '',
    tokens      INTEGER DEFAULT 0,
    created_at  REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_messages_session ON messages(session_id, id);

CREATE TABLE IF NOT EXISTS provider_health (
    provider      TEXT PRIMARY KEY,
    cooldown_until REAL DEFAULT 0,
    fail_streak   INTEGER DEFAULT 0,
    success       INTEGER DEFAULT 0,
    fail          INTEGER DEFAULT 0,
    latency_ema   REAL DEFAULT 0,
    ttft_ema      REAL DEFAULT 0,
    last_error    TEXT DEFAULT '',
    updated_at    REAL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS usage_log (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    day         TEXT NOT NULL,
    provider    TEXT NOT NULL,
    ok          INTEGER NOT NULL,
    tokens_in   INTEGER DEFAULT 0,
    tokens_out  INTEGER DEFAULT 0,
    latency_ms  REAL DEFAULT 0,
    created_at  REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_usage_day ON usage_log(day, provider);
"""


class Store:
    def __init__(self, path: str | Path = "crazytop_ai.db") -> None:
        self.path = str(path)
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._local = threading.local()
        with self._conn() as c:
            c.executescript(SCHEMA)

    # ---------- kết nối ----------
    def _conn(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(self.path, timeout=10, check_same_thread=False)
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA busy_timeout=10000")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.row_factory = sqlite3.Row
            self._local.conn = conn
        return conn

    def close(self) -> None:
        conn = getattr(self._local, "conn", None)
        if conn is not None:
            conn.close()
            self._local.conn = None

    # ---------- phiên ----------
    def ensure_session(self, session_id: str, title: str = "") -> None:
        now = time.time()
        c = self._conn()
        with self._lock:
            c.execute(
                "INSERT INTO sessions(id, title, created_at, updated_at) VALUES(?,?,?,?) "
                "ON CONFLICT(id) DO UPDATE SET updated_at=excluded.updated_at",
                (session_id, title, now, now),
            )
            c.commit()

    def add_message(
        self,
        session_id: str,
        role: str,
        content: str,
        provider: str = "",
        model: str = "",
        tokens: int = 0,
    ) -> None:
        now = time.time()
        c = self._conn()
        with self._lock:
            c.execute(
                "INSERT INTO messages(session_id, role, content, provider, model, tokens, created_at) "
                "VALUES(?,?,?,?,?,?,?)",
                (session_id, role, content, provider, model, tokens, now),
            )
            c.execute("UPDATE sessions SET updated_at=? WHERE id=?", (now, session_id))
            c.commit()

    def history(self, session_id: str, limit: int = 50) -> list[dict[str, Any]]:
        """Lấy `limit` message gần nhất, trả về theo thứ tự thời gian tăng dần."""
        c = self._conn()
        rows = c.execute(
            "SELECT role, content, provider, model, tokens FROM messages "
            "WHERE session_id=? ORDER BY id DESC LIMIT ?",
            (session_id, limit),
        ).fetchall()
        return [dict(r) for r in reversed(rows)]

    def count_messages(self, session_id: str) -> int:
        c = self._conn()
        row = c.execute("SELECT COUNT(*) AS n FROM messages WHERE session_id=?", (session_id,)).fetchone()
        return int(row["n"]) if row else 0

    def clear_session(self, session_id: str) -> int:
        c = self._conn()
        with self._lock:
            cur = c.execute("DELETE FROM messages WHERE session_id=?", (session_id,))
            c.commit()
        return cur.rowcount

    # ---------- sức khoẻ provider ----------
    def health(self, provider: str) -> dict[str, Any]:
        c = self._conn()
        row = c.execute("SELECT * FROM provider_health WHERE provider=?", (provider,)).fetchone()
        if not row:
            return {
                "provider": provider,
                "cooldown_until": 0.0,
                "fail_streak": 0,
                "success": 0,
                "fail": 0,
                "latency_ema": 0.0,
                "ttft_ema": 0.0,
                "last_error": "",
            }
        return dict(row)

    def record_success(self, provider: str, latency_ms: float, ttft_ms: float | None) -> None:
        h = self.health(provider)
        alpha = 0.3  # EMA: ưu tiên số đo gần đây
        lat = latency_ms if not h["latency_ema"] else alpha * latency_ms + (1 - alpha) * h["latency_ema"]
        ttft = h["ttft_ema"]
        if ttft_ms is not None:
            ttft = ttft_ms if not ttft else alpha * ttft_ms + (1 - alpha) * ttft
        c = self._conn()
        with self._lock:
            c.execute(
                "INSERT INTO provider_health(provider, cooldown_until, fail_streak, success, fail, "
                "latency_ema, ttft_ema, last_error, updated_at) VALUES(?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(provider) DO UPDATE SET cooldown_until=0, fail_streak=0, "
                "success=success+1, latency_ema=?, ttft_ema=?, updated_at=?",
                (provider, 0, 0, 1, 0, lat, ttft, "", time.time(), lat, ttft, time.time()),
            )
            c.commit()
        self._log_usage(provider, True)

    def record_failure(
        self, provider: str, error: str, cooldown: float, latency_ms: float = 0.0
    ) -> None:
        h = self.health(provider)
        c = self._conn()
        with self._lock:
            c.execute(
                "INSERT INTO provider_health(provider, cooldown_until, fail_streak, success, fail, "
                "last_error, updated_at) VALUES(?,?,?,?,?,?,?) "
                "ON CONFLICT(provider) DO UPDATE SET cooldown_until=?, fail_streak=fail_streak+1, "
                "fail=fail+1, last_error=?, updated_at=?",
                (
                    provider,
                    time.time() + cooldown,
                    1,
                    0,
                    1,
                    error[:300],
                    time.time(),
                    time.time() + cooldown,
                    error[:300],
                    time.time(),
                ),
            )
            c.commit()
        self._log_usage(provider, False, latency_ms=latency_ms)

    def is_cooling(self, provider: str) -> bool:
        return self.health(provider)["cooldown_until"] > time.time()

    # ---------- thống kê theo ngày ----------
    def _log_usage(
        self,
        provider: str,
        ok: bool,
        tokens_in: int = 0,
        tokens_out: int = 0,
        latency_ms: float = 0.0,
    ) -> None:
        day = time.strftime("%Y-%m-%d")
        c = self._conn()
        with self._lock:
            c.execute(
                "INSERT INTO usage_log(day, provider, ok, tokens_in, tokens_out, latency_ms, created_at) "
                "VALUES(?,?,?,?,?,?,?)",
                (day, provider, 1 if ok else 0, tokens_in, tokens_out, latency_ms, time.time()),
            )
            c.commit()

    def log_tokens(self, provider: str, tokens_in: int, tokens_out: int, latency_ms: float) -> None:
        day = time.strftime("%Y-%m-%d")
        c = self._conn()
        with self._lock:
            c.execute(
                "UPDATE usage_log SET tokens_in=?, tokens_out=? WHERE id=("
                "SELECT id FROM usage_log WHERE day=? AND provider=? ORDER BY id DESC LIMIT 1)",
                (tokens_in, tokens_out, day, provider),
            )
            c.commit()

    def used_today(self, provider: str) -> int:
        day = time.strftime("%Y-%m-%d")
        c = self._conn()
        row = c.execute(
            "SELECT COUNT(*) AS n FROM usage_log WHERE day=? AND provider=? AND ok=1",
            (day, provider),
        ).fetchone()
        return int(row["n"]) if row else 0

    def stats(self) -> dict[str, Any]:
        day = time.strftime("%Y-%m-%d")
        c = self._conn()
        rows = c.execute(
            "SELECT provider, SUM(ok) AS ok, SUM(1-ok) AS fail, SUM(tokens_in) AS tin, "
            "SUM(tokens_out) AS tout, AVG(latency_ms) AS lat FROM usage_log WHERE day=? "
            "GROUP BY provider",
            (day,),
        ).fetchall()
        out = {"day": day, "providers": {}}
        for r in rows:
            out["providers"][r["provider"]] = {
                "ok": int(r["ok"] or 0),
                "fail": int(r["fail"] or 0),
                "tokens_in": int(r["tin"] or 0),
                "tokens_out": int(r["tout"] or 0),
                "avg_latency_ms": round(float(r["lat"] or 0), 1),
            }
        return out

    def dump_provider_health(self) -> list[dict[str, Any]]:
        c = self._conn()
        rows = c.execute("SELECT * FROM provider_health ORDER BY provider").fetchall()
        return [dict(r) for r in rows]


def to_json(rows: Iterable[dict[str, Any]]) -> str:
    return json.dumps(list(rows), ensure_ascii=False, indent=2)
