"""v3.2 — Always-on store: timer + hộp thư sự kiện (event inbox) + outbox + nhật ký run.

Kiến trúc "always-on" (theo bài building-always-on-agents):
    trigger (message | timer | event) → 1 run ngắn → memory + quyền → outbox → gửi

Vì sao dùng SQLite chứ không phải hàng đợi trong RAM:
  - Bot (tay gửi) và server (não) là 2 TIẾN TRÌNH riêng. Hàng đợi trong RAM của
    server thì bot không thấy; bot restart là mất sạch.
  - SQLite + WAL đủ cho vài nghìn việc/ngày, 0 đồng, không thêm Redis/RabbitMQ.
  - Mọi thao tác "nhận việc" đều là UPDATE có điều kiện trong 1 transaction
    (BEGIN IMMEDIATE) nên 2 process không bao giờ cùng nhận 1 job.

Nguyên tắc an toàn:
  - Luôn cắt độ dài text/file trước khi ghi (tránh nhồi 20MB vào DB).
  - Timer repeat không bao giờ ngắn hơn MIN_REPEAT (chống bão vòng lặp).
  - Outbox thử lại có backoff luỹ thừa, quá MAX_ATTEMPTS thì 'dead' (không thử mãi).
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

WORKDIR = Path(os.getenv("CRAZYTOP_WORKDIR") or "data")
DB_PATH = Path(os.getenv("AGENT_DB") or str(WORKDIR / "agent.sqlite3"))

TZ = ZoneInfo(os.getenv("TIMEZONE", "Asia/Ho_Chi_Minh"))

MIN_REPEAT = int(os.getenv("AGENT_MIN_REPEAT_SECONDS", "60"))     # chống repeat 1 giây
MAX_ATTEMPTS = int(os.getenv("AGENT_OUTBOX_MAX_ATTEMPTS", "8"))  # ~8 lần là bỏ
MAX_TEXT = int(os.getenv("AGENT_MAX_TEXT", "200000"))            # 200k ký tự / 1 tin
CLAIM_LEASE = int(os.getenv("AGENT_CLAIM_LEASE", "600"))         # job treo quá 10' thì trả lại
# Số lần thử tối đa cho 1 việc (timer/event) trước khi coi là hỏng hẳn.
# Khác MAX_ATTEMPTS của outbox: não lỗi thì retry ít lần, gửi tin thì nhiều lần hơn.
MAX_TRIES = int(os.getenv("AGENT_MAX_TRIES", "3"))

_lock = threading.RLock()
_con: sqlite3.Connection | None = None


# ---------------------------------------------------------------- hạ tầng

def con() -> sqlite3.Connection:
    global _con
    with _lock:
        if _con is None:
            DB_PATH.parent.mkdir(parents=True, exist_ok=True)
            _con = sqlite3.connect(DB_PATH, check_same_thread=False, timeout=10)
            _con.row_factory = sqlite3.Row
            _con.execute("PRAGMA journal_mode=WAL")
            _con.execute("PRAGMA busy_timeout=8000")
            _con.executescript(
                """
                CREATE TABLE IF NOT EXISTS timers (
                    id          INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id     INTEGER NOT NULL DEFAULT 0,
                    chat_id     INTEGER NOT NULL DEFAULT 0,
                    lang        TEXT    DEFAULT 'vi',
                    kind        TEXT    DEFAULT 'remind',
                    payload     TEXT    NOT NULL DEFAULT '',
                    run_at      REAL    NOT NULL,
                    repeat_secs INTEGER DEFAULT 0,
                    status      TEXT    NOT NULL DEFAULT 'pending',
                    attempts    INTEGER DEFAULT 0,
                    result      TEXT    DEFAULT '',
                    created_at  REAL,
                    fired_at    REAL
                );
                CREATE INDEX IF NOT EXISTS idx_timer_due ON timers(status, run_at);
                CREATE INDEX IF NOT EXISTS idx_timer_user ON timers(user_id, status, run_at);

                CREATE TABLE IF NOT EXISTS events (
                    id           INTEGER PRIMARY KEY AUTOINCREMENT,
                    source       TEXT    DEFAULT 'api',
                    etype        TEXT    DEFAULT 'message',
                    payload      TEXT    NOT NULL DEFAULT '',
                    dedupe_key   TEXT    UNIQUE,
                    user_id      INTEGER DEFAULT 0,
                    chat_id      INTEGER DEFAULT 0,
                    lang         TEXT    DEFAULT 'vi',
                    status       TEXT    NOT NULL DEFAULT 'new',
                    attempts     INTEGER DEFAULT 0,
                    result       TEXT    DEFAULT '',
                    received_at  REAL,
                    processed_at REAL,
                    claimed_at   REAL
                );
                CREATE INDEX IF NOT EXISTS idx_event_status ON events(status, id);

                CREATE TABLE IF NOT EXISTS outbox (
                    id          INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id     INTEGER DEFAULT 0,
                    chat_id     INTEGER NOT NULL,
                    kind        TEXT    NOT NULL DEFAULT 'message',
                    text        TEXT    DEFAULT '',
                    file_name   TEXT    DEFAULT '',
                    caption     TEXT    DEFAULT '',
                    reply_to    INTEGER DEFAULT 0,
                    origin      TEXT    DEFAULT 'cycle',
                    status      TEXT    NOT NULL DEFAULT 'pending',
                    attempts    INTEGER DEFAULT 0,
                    next_try_at REAL    DEFAULT 0,
                    last_error  TEXT    DEFAULT '',
                    created_at  REAL,
                    sent_at     REAL
                );
                CREATE INDEX IF NOT EXISTS idx_outbox_pending ON outbox(status, next_try_at, id);

                CREATE TABLE IF NOT EXISTS runs (
                    id         INTEGER PRIMARY KEY AUTOINCREMENT,
                    trigger    TEXT,
                    user_id    INTEGER DEFAULT 0,
                    chat_id    INTEGER DEFAULT 0,
                    input      TEXT,
                    answer     TEXT,
                    status     TEXT,
                    error      TEXT,
                    started_at REAL,
                    finished_at REAL,
                    ms         INTEGER
                );
                CREATE INDEX IF NOT EXISTS idx_runs_time ON runs(started_at);
                """
            )
            _migrate(_con)
            _con.commit()
    return _con


_SCHEMA_ADDS = {
    # bảng: [(cột, kiểu)] — thêm dần cho DB cũ đang chạy trên VPS
    "events": [("claimed_at", "REAL")],
}


def _migrate(c: sqlite3.Connection) -> None:
    """Thêm cột mới vào DB cũ (CREATE TABLE IF NOT EXISTS không tự thêm cột).

    Không có bước này thì bot đang chạy từ v3.2 sẽ lỗi 'no such column claimed_at'
    ngay khi nâng cấp — người dùng mất việc hẹn giờ mà không hiểu vì sao.
    """
    for table, cols in _SCHEMA_ADDS.items():
        try:
            have = {r[1] for r in c.execute(f"PRAGMA table_info({table})").fetchall()}
        except sqlite3.Error:
            continue
        for name, typ in cols:
            if name in have:
                continue
            try:
                c.execute(f"ALTER TABLE {table} ADD COLUMN {name} {typ}")
            except sqlite3.Error:
                pass


def reset() -> None:
    """Đóng connection (test dùng khi đổi AGENT_DB giữa các ca)."""
    global _con
    with _lock:
        if _con is not None:
            try:
                _con.close()
            except Exception:  # noqa: BLE001
                pass
            _con = None


def _clip(s: str | None, limit: int = MAX_TEXT) -> str:
    s = s or ""
    return s if len(s) <= limit else s[:limit] + "\n…[đã cắt]"


# ---------------------------------------------------------------- thời gian

_UNITS = {
    "s": 1, "giay": 1, "giây": 1, "sec": 1, "second": 1, "seconds": 1,
    "m": 60, "p": 60, "ph": 60, "phut": 60, "phút": 60, "min": 60, "minute": 60, "minutes": 60,
    "h": 3600, "gio": 3600, "giờ": 3600, "tieng": 3600, "tiếng": 3600,
    "hour": 3600, "hours": 3600,
    "d": 86400, "ngay": 86400, "ngày": 86400, "day": 86400, "days": 86400,
    "w": 604800, "tuan": 604800, "tuần": 604800, "week": 604800, "weeks": 604800,
}
_REL_RE = re.compile(r"(\d+(?:[.,]\d+)?)\s*([a-zA-ZÀ-ỹ]+)")
_REL_CUT = re.compile(r"^\s*(?:in|sau|trong|sau\s+khi|sau\s+)\s+", re.IGNORECASE)


def _as_number(tok: str) -> float:
    return float(tok.replace(",", "."))


def parse_when(spec: str | int | float | None, *, now: float | None = None) -> float:
    """Đổi chuỗi thời gian của người dùng thành epoch (giây).

    Nhận: "in 30m" · "sau 2 giờ" · "30 phút" · "1h30" · "2 giờ 15 phút"
          "20:30" · "20h30" · "2026-12-21 08:00" · "21/12/2026 08:00" · ISO-8601
    Sai → ValueError (caller trả lời người dùng, không tự đoán bừa).
    """
    now = time.time() if now is None else now
    if isinstance(spec, (int, float)):
        ts = float(spec)
        if ts > 1e11:      # mili-giây do client gửi lên
            ts /= 1000.0
        return ts

    raw = (spec or "").strip()
    if not raw:
        raise ValueError("thiếu thời gian")
    low = raw.lower()
    if low in ("now", "ngay", "bây giờ", "bay gio", "luôn"):
        return now

    # 1) ISO-8601 có/không có timezone
    try:
        iso = raw.replace("Z", "+00:00")
        dt = datetime.fromisoformat(iso)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=TZ)
        return dt.timestamp()
    except ValueError:
        pass

    # 2) kiểu tương đối: in 30m / sau 2 giờ 15 phút / 1h30
    rel = _REL_CUT.sub("", raw)
    if re.fullmatch(r"\d+(?:[.,]\d+)?[hm]", rel.strip().lower()) and len(rel.strip()) <= 5:
        m = re.fullmatch(r"(\d+(?:[.,]\d+)?)([hm])", rel.strip().lower())
        if m:
            return now + _as_number(m.group(1)) * _UNITS[m.group(2)]

    parts = _REL_RE.findall(rel)
    if parts:
        total = 0.0
        ok = False
        for num, unit in parts:
            key = unit.lower().strip(".")
            if key in _UNITS:
                total += _as_number(num) * _UNITS[key]
                ok = True
            else:
                ok = False
                break
        if ok and total > 0:
            return now + total

    # 3) giờ trong ngày: 20:30 / 20h30 / 8:5
    m = re.fullmatch(r"(\d{1,2})\s*[:hH]\s*(\d{1,2})", raw.strip())
    if m:
        hh, mm = int(m.group(1)), int(m.group(2))
        if not (0 <= hh < 24 and 0 <= mm < 60):
            raise ValueError("giờ không hợp lệ")
        today = datetime.fromtimestamp(now, TZ).replace(
            hour=hh, minute=mm, second=0, microsecond=0
        )
        ts = today.timestamp()
        if ts <= now:
            ts = (today + timedelta(days=1)).timestamp()
        return ts

    # 4) ngày + giờ: 21/12/2026 08:00, 2026-12-21 08:00, 21-12 08:00
    for fmt in (
        "%d/%m/%Y %H:%M", "%d/%m/%Y %H:%M:%S", "%d-%m-%Y %H:%M",
        "%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S", "%d/%m %H:%M", "%d-%m %H:%M",
    ):
        try:
            dt = datetime.strptime(raw.strip(), fmt)
        except ValueError:
            continue
        if dt.year == 1900:  # "%d/%m %H:%M" không có năm
            dt = dt.replace(year=datetime.fromtimestamp(now, TZ).year)
        dt = dt.replace(tzinfo=TZ)
        if fmt.startswith("%d/%m %H") and dt.timestamp() <= now:
            dt = dt.replace(year=dt.year + 1)
        return dt.timestamp()

    raise ValueError(f"không hiểu thời gian: {raw!r}")


def fmt_ts(ts: float | None, *, with_date: bool = True) -> str:
    if not ts:
        return "—"
    dt = datetime.fromtimestamp(float(ts), TZ)
    return dt.strftime("%d/%m/%Y %H:%M" if with_date else "%H:%M")


# ---------------------------------------------------------------- timers

def set_timer(
    user_id: int,
    chat_id: int,
    when: str | float,
    payload: str,
    *,
    kind: str = "remind",
    repeat_secs: int = 0,
    lang: str = "vi",
) -> dict:
    """Đặt 1 việc hẹn giờ. repeat_secs>0 = lặp lại (tối thiểu MIN_REPEAT giây)."""
    payload = (payload or "").strip()
    if not payload:
        return {"ok": False, "error": "thiếu nội dung cho việc hẹn giờ"}
    if not chat_id:
        return {"ok": False, "error": "thiếu chat_id"}
    try:
        run_at = parse_when(when)
    except ValueError as e:
        return {"ok": False, "error": str(e)}
    repeat_secs = int(repeat_secs or 0)
    if repeat_secs and repeat_secs < MIN_REPEAT:
        repeat_secs = MIN_REPEAT
    if run_at <= time.time() - 60:
        return {"ok": False, "error": "thời điểm đó đã qua rồi"}

    c = con()
    with _lock:
        cur = c.execute(
            "INSERT INTO timers(user_id, chat_id, lang, kind, payload, run_at, repeat_secs,"
            " status, created_at) VALUES(?,?,?,?,?,?,?, 'pending', ?)",
            (int(user_id or 0), int(chat_id), lang or "vi", kind, _clip(payload),
             run_at, repeat_secs, time.time()),
        )
        c.commit()
        tid = cur.lastrowid
    out = {
        "ok": True,
        "id": tid,
        "run_at": run_at,
        "run_at_text": fmt_ts(run_at),
        "repeat_secs": repeat_secs,
        "kind": kind,
    }
    if repeat_secs:
        out["repeat_text"] = _repeat_text(repeat_secs)
    return out


def _repeat_text(secs: int) -> str:
    if secs % 86400 == 0:
        return f"mỗi {secs // 86400} ngày"
    if secs % 3600 == 0:
        return f"mỗi {secs // 3600} giờ"
    if secs % 60 == 0:
        return f"mỗi {secs // 60} phút"
    return f"mỗi {secs} giây"


def list_timers(user_id: int, *, include_done: bool = False, limit: int = 20) -> list[dict]:
    q = "SELECT * FROM timers WHERE user_id=?"
    args: list = [int(user_id or 0)]
    if not include_done:
        q += " AND status IN ('pending','running')"
    q += " ORDER BY run_at ASC LIMIT ?"
    args.append(int(limit))
    with _lock:
        rows = con().execute(q, args).fetchall()
    return [dict(r) for r in rows]


def cancel_timer(user_id: int, which: str | int = "all") -> dict:
    """Huỷ 1 việc (theo id) hoặc toàn bộ việc đang chờ của user."""
    c = con()
    with _lock:
        if str(which) in ("all", "het", "hết", "*", ""):
            cur = c.execute(
                "UPDATE timers SET status='cancelled'"
                " WHERE user_id=? AND status IN ('pending','running')",
                (int(user_id or 0),),
            )
        else:
            try:
                tid = int(which)
            except (TypeError, ValueError):
                return {"ok": False, "error": "id không hợp lệ"}
            cur = c.execute(
                "UPDATE timers SET status='cancelled'"
                " WHERE id=? AND user_id=? AND status IN ('pending','running')",
                (tid, int(user_id or 0)),
            )
        c.commit()
        return {"ok": True, "cancelled": cur.rowcount}


def claim_timers(limit: int = 5, *, now: float | None = None) -> list[dict]:
    """Lấy các việc đã tới giờ và GIÀNH chúng (2 process không nhận trùng)."""
    now = time.time() if now is None else now
    c = con()
    with _lock:
        c.execute("BEGIN IMMEDIATE")
        try:
            rows = c.execute(
                "SELECT * FROM timers WHERE status='pending' AND run_at<=?"
                " ORDER BY run_at ASC LIMIT ?",
                (now, int(limit)),
            ).fetchall()
            ids = [r["id"] for r in rows]
            if ids:
                c.executemany(
                    "UPDATE timers SET status='running', attempts=attempts+1, fired_at=?"
                    " WHERE id=? AND status='pending'",
                    [(now, i) for i in ids],
                )
            c.commit()
        except Exception:
            c.rollback()
            raise
    return [dict(r) for r in rows]


def finish_timer(timer_id: int, *, ok: bool = True, result: str = "") -> dict:
    """Kết thúc 1 việc. Nếu là việc lặp → hẹn lần kế tiếp thay vì đóng."""
    c = con()
    with _lock:
        row = c.execute("SELECT * FROM timers WHERE id=?", (int(timer_id),)).fetchone()
        if not row:
            return {"ok": False, "error": "không thấy việc"}
        if not ok:
            c.execute(
                "UPDATE timers SET status='failed', result=? WHERE id=?",
                (_clip(result, 2000), int(timer_id)),
            )
            c.commit()
            return {"ok": True, "status": "failed"}

        repeat = int(row["repeat_secs"] or 0)
        if repeat > 0:
            # mốc kế tiếp tính từ run_at cũ (không trôi giờ), nhảy qua các mốc đã lỡ
            nxt = float(row["run_at"]) + repeat
            now = time.time()
            if nxt <= now:
                missed = int((now - nxt) // repeat) + 1
                nxt += missed * repeat
            c.execute(
                "UPDATE timers SET status='pending', run_at=?, result=?, fired_at=NULL"
                " WHERE id=?",
                (nxt, _clip(result, 2000), int(timer_id)),
            )
            c.commit()
            return {"ok": True, "status": "pending", "next_run_at": nxt}
        c.execute(
            "UPDATE timers SET status='done', result=? WHERE id=?",
            (_clip(result, 2000), int(timer_id)),
        )
        c.commit()
        return {"ok": True, "status": "done"}


def retry_failed(
    *,
    max_attempts: int = MAX_TRIES,
    backoff: float = 60.0,
    kinds: tuple[str, ...] = ("timers", "events"),
    now: float | None = None,
) -> dict:
    """Đưa việc LỖI trở lại hàng đợi, có giãn cách — thay vì chết luôn.

    Vì sao cần: hết giờ model, mạng chập, hoặc model trả rỗng → timer/event bị
    đánh 'failed' là mất việc của người dùng. Retry có backoff (lần 1 chờ
    `backoff`, lần 2 chờ gấp đôi) và có trần `max_attempts` để không lặp vô hạn.

    Trả {"timers": n, "events": n, "skipped": n}.
    """
    now = time.time() if now is None else now
    max_attempts = max(1, int(max_attempts))
    out = {"timers": 0, "events": 0, "skipped": 0}
    c = con()
    with _lock:
        if "timers" in kinds:
            rows = c.execute(
                "SELECT id, attempts, run_at FROM timers WHERE status='failed'"
                " AND attempts<? ORDER BY id LIMIT 50",
                (max_attempts,),
            ).fetchall()
            for r in rows:
                tries = int(r["attempts"] or 0)
                delay = backoff * (2 ** max(0, tries - 1))
                c.execute(
                    "UPDATE timers SET status='pending', run_at=?, result=''"
                    " WHERE id=? AND status='failed'",
                    (max(now, now + delay), int(r["id"])),
                )
                out["timers"] += 1
            out["skipped"] += c.execute(
                "SELECT COUNT(*) FROM timers WHERE status='failed' AND attempts>=?",
                (max_attempts,),
            ).fetchone()[0]
        if "events" in kinds:
            rows = c.execute(
                "SELECT id, attempts FROM events WHERE status='failed'"
                " AND attempts<? ORDER BY id LIMIT 50",
                (max_attempts,),
            ).fetchall()
            for r in rows:
                c.execute(
                    "UPDATE events SET status='new', result='' WHERE id=? AND status='failed'",
                    (int(r["id"]),),
                )
                out["events"] += 1
            out["skipped"] += c.execute(
                "SELECT COUNT(*) FROM events WHERE status='failed' AND attempts>=?",
                (max_attempts,),
            ).fetchone()[0]
        c.commit()
    return out


def release_stale(now: float | None = None) -> int:
    """Trả lại việc bị treo (process chết giữa chừng) về hàng đợi.

    Mỗi lần GIÀNH việc đều đóng dấu thời điểm giành (timers.fired_at,
    events.claimed_at, outbox.next_try_at đóng vai "hạn giữ"). Quá CLAIM_LEASE
    mà việc vẫn ở trạng thái 'running'/'sending' nghĩa là tiến trình giữ nó đã
    chết → trả lại. Nhờ vậy KHÔNG bao giờ trả lại một việc đang chạy thật
    (bản cũ so với created_at/received_at nên có thể gửi trùng tin).
    """
    now = time.time() if now is None else now
    cutoff = now - CLAIM_LEASE
    c = con()
    with _lock:
        cur = c.execute(
            "UPDATE timers SET status='pending' WHERE status='running' AND fired_at<?",
            (cutoff,),
        )
        cur2 = c.execute(
            "UPDATE events SET status='new' WHERE status='running'"
            " AND COALESCE(claimed_at, received_at)<?",
            (cutoff,),
        )
        cur3 = c.execute(
            "UPDATE outbox SET status='pending' WHERE status='sending' AND next_try_at<?",
            (now,),
        )
        c.commit()
    return cur.rowcount + cur2.rowcount + cur3.rowcount


# ---------------------------------------------------------------- events

def push_event(
    payload: str,
    *,
    source: str = "api",
    etype: str = "message",
    dedupe_key: str | None = None,
    user_id: int = 0,
    chat_id: int = 0,
    lang: str = "vi",
) -> dict:
    """Bỏ 1 sự kiện vào hộp thư. dedupe_key trùng → không tạo bản thứ 2."""
    payload = (payload or "").strip()
    if not payload:
        return {"ok": False, "error": "payload rỗng"}
    c = con()
    with _lock:
        try:
            cur = c.execute(
                "INSERT INTO events(source, etype, payload, dedupe_key, user_id, chat_id,"
                " lang, status, received_at) VALUES(?,?,?,?,?,?,?, 'new', ?)",
                (source, etype, _clip(payload), dedupe_key, int(user_id or 0),
                 int(chat_id or 0), lang or "vi", time.time()),
            )
            c.commit()
            return {"ok": True, "id": cur.lastrowid, "duplicate": False}
        except sqlite3.IntegrityError:
            c.rollback()
            row = c.execute(
                "SELECT id, status FROM events WHERE dedupe_key=?", (dedupe_key,)
            ).fetchone()
            return {
                "ok": True,
                "id": row["id"] if row else 0,
                "duplicate": True,
                "status": row["status"] if row else "",
            }


def claim_events(limit: int = 5) -> list[dict]:
    c = con()
    with _lock:
        c.execute("BEGIN IMMEDIATE")
        try:
            now = time.time()
            rows = c.execute(
                "SELECT * FROM events WHERE status='new' ORDER BY id ASC LIMIT ?",
                (int(limit),),
            ).fetchall()
            ids = [r["id"] for r in rows]
            if ids:
                c.executemany(
                    "UPDATE events SET status='running', attempts=attempts+1, claimed_at=?"
                    " WHERE id=? AND status='new'",
                    [(now, i) for i in ids],
                )
            c.commit()
        except Exception:
            c.rollback()
            raise
    return [dict(r) for r in rows]


def finish_event(event_id: int, *, ok: bool = True, result: str = "") -> None:
    c = con()
    with _lock:
        c.execute(
            "UPDATE events SET status=?, result=?, processed_at=? WHERE id=?",
            ("done" if ok else "failed", _clip(result, 2000), time.time(), int(event_id)),
        )
        c.commit()


# ---------------------------------------------------------------- outbox

def enqueue(
    chat_id: int,
    text: str = "",
    *,
    kind: str = "message",
    file_name: str = "",
    caption: str = "",
    user_id: int = 0,
    reply_to: int = 0,
    origin: str = "cycle",
) -> dict:
    """Xếp 1 tin cần gửi. Bot sẽ nhặt và gửi (kể cả khi não đã chạy xong)."""
    if not chat_id:
        return {"ok": False, "error": "thiếu chat_id"}
    if kind not in ("message", "document"):
        return {"ok": False, "error": f"kind không hợp lệ: {kind}"}
    if kind == "message" and not (text or "").strip():
        return {"ok": False, "error": "tin rỗng"}
    if kind == "document" and not (file_name or "").strip():
        return {"ok": False, "error": "thiếu tên file"}
    c = con()
    with _lock:
        cur = c.execute(
            "INSERT INTO outbox(chat_id, user_id, kind, text, file_name, caption, reply_to,"
            " origin, status, next_try_at, created_at)"
            " VALUES(?,?,?,?,?,?,?,?, 'pending', ?, ?)",
            (int(chat_id), int(user_id or 0), kind, _clip(text), file_name,
             _clip(caption, 900), int(reply_to or 0), origin, time.time(), time.time()),
        )
        c.commit()
        return {"ok": True, "id": cur.lastrowid}


def claim_outbox(limit: int = 10, *, now: float | None = None) -> list[dict]:
    now = time.time() if now is None else now
    c = con()
    with _lock:
        c.execute("BEGIN IMMEDIATE")
        try:
            rows = c.execute(
                "SELECT * FROM outbox WHERE status='pending' AND next_try_at<=?"
                " ORDER BY id ASC LIMIT ?",
                (now, int(limit)),
            ).fetchall()
            ids = [r["id"] for r in rows]
            if ids:
                # next_try_at giờ đóng vai "hạn giữ": đang gửi thì đẩy ra xa,
                # quá hạn (CLAIM_LEASE) mà vẫn 'sending' = process gửi đã chết.
                c.executemany(
                    "UPDATE outbox SET status='sending', attempts=attempts+1, next_try_at=?"
                    " WHERE id=? AND status='pending'",
                    [(now + CLAIM_LEASE, i) for i in ids],
                )
            c.commit()
        except Exception:
            c.rollback()
            raise
    return [dict(r) for r in rows]


def outbox_sent(outbox_id: int) -> None:
    c = con()
    with _lock:
        c.execute(
            "UPDATE outbox SET status='sent', sent_at=? WHERE id=?", (time.time(), int(outbox_id))
        )
        c.commit()


def outbox_fail(outbox_id: int, error: str = "", *, max_attempts: int | None = None) -> dict:
    """Gửi lỗi → hẹn thử lại với backoff luỹ thừa (5s, 10s, 20s … tối đa 10 phút)."""
    cap = MAX_ATTEMPTS if max_attempts is None else int(max_attempts)
    c = con()
    with _lock:
        row = c.execute("SELECT attempts FROM outbox WHERE id=?", (int(outbox_id),)).fetchone()
        attempts = int(row["attempts"]) if row else 1
        if attempts >= cap:
            c.execute(
                "UPDATE outbox SET status='dead', last_error=? WHERE id=?",
                (_clip(error, 500), int(outbox_id)),
            )
            c.commit()
            return {"ok": True, "status": "dead", "attempts": attempts}
        delay = min(600, 5 * (2 ** max(0, attempts - 1)))
        c.execute(
            "UPDATE outbox SET status='pending', last_error=?, next_try_at=? WHERE id=?",
            (_clip(error, 500), time.time() + delay, int(outbox_id)),
        )
        c.commit()
        return {"ok": True, "status": "pending", "retry_in": delay, "attempts": attempts}


def outbox_pending(limit: int = 20) -> list[dict]:
    with _lock:
        rows = con().execute(
            "SELECT * FROM outbox WHERE status='pending' ORDER BY id ASC LIMIT ?", (int(limit),)
        ).fetchall()
    return [dict(r) for r in rows]


# ---------------------------------------------------------------- runs + stats

def log_run(
    trigger: str,
    *,
    user_id: int = 0,
    chat_id: int = 0,
    text: str = "",
    answer: str = "",
    status: str = "ok",
    error: str = "",
    started_at: float | None = None,
) -> int:
    started = started_at or time.time()
    c = con()
    with _lock:
        cur = c.execute(
            "INSERT INTO runs(trigger, user_id, chat_id, input, answer, status, error,"
            " started_at, finished_at, ms) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (trigger, int(user_id or 0), int(chat_id or 0), _clip(text, 4000),
             _clip(answer, 8000), status, _clip(error, 1000), started, time.time(),
             int((time.time() - started) * 1000)),
        )
        c.commit()
        return cur.lastrowid


def stats() -> dict:
    c = con()
    with _lock:
        def one(sql: str, *a) -> int:
            row = c.execute(sql, a).fetchone()
            return int(row[0] or 0) if row else 0

        return {
            "db": str(DB_PATH),
            "timers_pending": one("SELECT COUNT(*) FROM timers WHERE status IN ('pending','running')"),
            "timers_due": one(
                "SELECT COUNT(*) FROM timers WHERE status='pending' AND run_at<=?", time.time()
            ),
            "events_new": one("SELECT COUNT(*) FROM events WHERE status IN ('new','running')"),
            "outbox_pending": one("SELECT COUNT(*) FROM outbox WHERE status='pending'"),
            "outbox_dead": one("SELECT COUNT(*) FROM outbox WHERE status='dead'"),
            "outbox_sent_today": one(
                "SELECT COUNT(*) FROM outbox WHERE status='sent' AND sent_at>=?",
                time.time() - 86400,
            ),
            "runs_today": one("SELECT COUNT(*) FROM runs WHERE started_at>=?", time.time() - 86400),
            "timers_failed": one("SELECT COUNT(*) FROM timers WHERE status='failed'"),
            "events_failed": one("SELECT COUNT(*) FROM events WHERE status='failed'"),
            "events_done": one("SELECT COUNT(*) FROM events WHERE status='done'"),
            "runs_failed_today": one(
                "SELECT COUNT(*) FROM runs WHERE status!='ok' AND started_at>=?",
                time.time() - 86400,
            ),
            "max_tries": MAX_TRIES,
            "last_run": _last_run(),
        }


def _last_run() -> dict | None:
    with _lock:
        row = con().execute(
            "SELECT trigger, status, ms, finished_at, substr(input,1,80) AS inp"
            " FROM runs ORDER BY id DESC LIMIT 1"
        ).fetchone()
    if not row:
        return None
    d = dict(row)
    d["finished_text"] = fmt_ts(d.get("finished_at"))
    return d


def list_runs(limit: int = 20, *, status: str | None = None) -> list[dict]:
    """Lịch sử các run gần nhất (mới nhất trước) để xem bot đã làm gì."""
    limit = max(1, min(int(limit), 200))
    sql = (
        "SELECT id, trigger, user_id, chat_id, status, error, started_at, finished_at, ms,"
        " substr(input,1,200) AS input, substr(answer,1,200) AS answer FROM runs"
    )
    args: tuple = ()
    if status:
        sql += " WHERE status=?"
        args = (status,)
    sql += " ORDER BY id DESC LIMIT ?"
    with _lock:
        rows = con().execute(sql, (*args, limit)).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["when"] = fmt_ts(d.get("started_at"))
        out.append(d)
    return out


def purge(days: int = 14) -> int:
    """Dọn lịch sử cũ cho DB khỏi phình (giữ nguyên việc đang chờ)."""
    cutoff = time.time() - max(1, int(days)) * 86400
    c = con()
    with _lock:
        n = 0
        n += c.execute("DELETE FROM runs WHERE finished_at<?", (cutoff,)).rowcount
        n += c.execute(
            "DELETE FROM outbox WHERE status='sent' AND sent_at<?", (cutoff,)
        ).rowcount
        n += c.execute(
            "DELETE FROM events WHERE status IN ('done','failed') AND processed_at<?", (cutoff,)
        ).rowcount
        n += c.execute(
            "DELETE FROM timers WHERE status IN ('done','cancelled','failed') AND run_at<?",
            (cutoff,),
        ).rowcount
        c.commit()
    return n


def dumps(obj) -> str:  # tiện cho test/CLI
    return json.dumps(obj, ensure_ascii=False, indent=2, default=str)
