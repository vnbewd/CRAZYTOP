# -*- coding: utf-8 -*-
"""Lớp DB của bot. SQLite, WAL, 1 connection + lock (bot chạy 1 process).

Bảng:
  users      ngôn ngữ, điểm, số lượt dùng, lần nhận quà, state chờ nhập
  groups     ngôn ngữ nhóm + welcome/rules/banwords/antispam + đếm thống kê
  messages   hội thoại (để "Trò chuyện mới" xoá đúng phần chat)
  files      file người dùng gửi (để "Xoá hết" biết phải xoá gì)
  invites    ai mời ai, đã tính hợp lệ chưa
  tickets    góp ý / báo lỗi
  topups     yêu cầu nạp điểm
"""
from __future__ import annotations

import datetime as dt
import json
import sqlite3
import threading
from zoneinfo import ZoneInfo

from . import config

TZ = ZoneInfo(config.TIMEZONE)
_lock = threading.RLock()
_con: sqlite3.Connection | None = None


def today() -> str:
    return dt.datetime.now(TZ).strftime("%Y-%m-%d")


def now() -> str:
    return dt.datetime.now(TZ).isoformat(timespec="seconds")


def con() -> sqlite3.Connection:
    global _con
    with _lock:
        if _con is None:
            config.DB_PATH.parent.mkdir(parents=True, exist_ok=True)
            _con = sqlite3.connect(config.DB_PATH, check_same_thread=False)
            _con.row_factory = sqlite3.Row
            _con.execute("PRAGMA journal_mode=WAL")
            _con.execute("PRAGMA busy_timeout=5000")
            _init(_con)
    return _con


def _init(c: sqlite3.Connection) -> None:
    c.executescript(
        """
        CREATE TABLE IF NOT EXISTS users (
            user_id      INTEGER PRIMARY KEY,
            username     TEXT DEFAULT '',
            first_name   TEXT DEFAULT '',
            lang         TEXT,
            points       INTEGER DEFAULT 0,
            used_today   INTEGER DEFAULT 0,
            used_total   INTEGER DEFAULT 0,
            msg_count    INTEGER DEFAULT 0,
            invited      INTEGER DEFAULT 0,
            valid        INTEGER DEFAULT 0,
            last_daily   TEXT,
            state        TEXT,
            state_data   TEXT,
            state_at     TEXT,
            seen         INTEGER DEFAULT 0,
            created      TEXT
        );
        CREATE TABLE IF NOT EXISTS groups (
            chat_id     INTEGER PRIMARY KEY,
            title       TEXT DEFAULT '',
            lang        TEXT DEFAULT 'vi',
            welcome     TEXT,
            rules       TEXT,
            banwords    TEXT DEFAULT '',
            antispam    INTEGER DEFAULT 1,
            msgs_today  INTEGER DEFAULT 0,
            msgs_total  INTEGER DEFAULT 0,
            banned_cnt  INTEGER DEFAULT 0,
            spam_cnt    INTEGER DEFAULT 0,
            day         TEXT
        );
        CREATE TABLE IF NOT EXISTS messages (
            id       INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id  INTEGER NOT NULL,
            scope    TEXT DEFAULT 'chat',
            role     TEXT,
            content  TEXT,
            ts       TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_msg_user ON messages(user_id, scope, id);
        CREATE TABLE IF NOT EXISTS files (
            id      INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            name    TEXT,
            path    TEXT,
            ts      TEXT
        );
        CREATE TABLE IF NOT EXISTS invites (
            invitee_id INTEGER PRIMARY KEY,
            inviter_id INTEGER NOT NULL,
            valid      INTEGER DEFAULT 0,
            created    TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_inv_inviter ON invites(inviter_id);
        CREATE TABLE IF NOT EXISTS tickets (
            id      INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            text    TEXT,
            status  TEXT DEFAULT 'new',
            ts      TEXT
        );
        CREATE TABLE IF NOT EXISTS topups (
            id      INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            pkg     TEXT,
            amount  TEXT,
            points  INTEGER,
            status  TEXT DEFAULT 'pending',
            ts      TEXT
        );
        -- v3.1: người được "dạy" qua /teach (hồ sơ do chủ bot tự nguyện lưu)
        CREATE TABLE IF NOT EXISTS persons (
            id        INTEGER PRIMARY KEY AUTOINCREMENT,
            owner_id  INTEGER NOT NULL,
            name      TEXT    NOT NULL,
            full_name TEXT    DEFAULT '',
            dob       TEXT    DEFAULT '',
            cccd      TEXT    DEFAULT '',
            phone     TEXT    DEFAULT '',
            address   TEXT    DEFAULT '',
            note      TEXT    DEFAULT '',
            created   TEXT,
            updated   TEXT,
            UNIQUE(owner_id, name)
        );
        CREATE INDEX IF NOT EXISTS idx_persons_owner ON persons(owner_id, name);
        """
    )
    c.commit()
    # migration nhẹ: DB cũ chưa có cột seen
    for col, ddl in (("seen", "ALTER TABLE users ADD COLUMN seen INTEGER DEFAULT 0"),):
        try:
            cols = [r[1] for r in c.execute("PRAGMA table_info(users)").fetchall()]
            if col not in cols:
                c.execute(ddl)
                c.commit()
        except sqlite3.OperationalError:
            pass

    # v3.1 — migration cho /teach: bảng persons có thể đã tồn tại từ bản thử nghiệm
    # thiếu cột. Chạy lặp lại nhiều lần vô hại (chỉ ALTER khi cột chưa có).
    _migrate_persons(c)


def _migrate_persons(c: sqlite3.Connection) -> list[str]:
    """Bổ sung cột còn thiếu cho persons. Trả về danh sách cột vừa thêm (để log)."""
    added: list[str] = []
    want = {
        "full_name": "ALTER TABLE persons ADD COLUMN full_name TEXT DEFAULT ''",
        "dob": "ALTER TABLE persons ADD COLUMN dob TEXT DEFAULT ''",
        "cccd": "ALTER TABLE persons ADD COLUMN cccd TEXT DEFAULT ''",
        "phone": "ALTER TABLE persons ADD COLUMN phone TEXT DEFAULT ''",
        "address": "ALTER TABLE persons ADD COLUMN address TEXT DEFAULT ''",
        "note": "ALTER TABLE persons ADD COLUMN note TEXT DEFAULT ''",
        "created": "ALTER TABLE persons ADD COLUMN created TEXT",
        "updated": "ALTER TABLE persons ADD COLUMN updated TEXT",
    }
    try:
        cols = {r[1] for r in c.execute("PRAGMA table_info(persons)").fetchall()}
    except sqlite3.OperationalError:
        return added
    for col, ddl in want.items():
        if col in cols:
            continue
        try:
            c.execute(ddl)
            c.commit()
            added.append(col)
        except sqlite3.OperationalError:
            pass
    return added


# ---------------------------------------------------------------- users

def ensure_user(user_id: int, username: str = "", first_name: str = "") -> sqlite3.Row:
    c = con()
    with _lock:
        row = c.execute("SELECT * FROM users WHERE user_id=?", (user_id,)).fetchone()
        if row is None:
            c.execute(
                "INSERT INTO users(user_id, username, first_name, points, created) VALUES (?,?,?,?,?)",
                (user_id, username or "", first_name or "", config.SIGNUP_BONUS, now()),
            )
            c.commit()
            row = c.execute("SELECT * FROM users WHERE user_id=?", (user_id,)).fetchone()
        elif username and row["username"] != username:
            c.execute("UPDATE users SET username=? WHERE user_id=?", (username, user_id))
            c.commit()
            row = c.execute("SELECT * FROM users WHERE user_id=?", (user_id,)).fetchone()
    return row


def get_user(user_id: int) -> sqlite3.Row | None:
    return con().execute("SELECT * FROM users WHERE user_id=?", (user_id,)).fetchone()


def get_user_lang(user_id: int) -> str | None:
    row = con().execute("SELECT lang FROM users WHERE user_id=?", (user_id,)).fetchone()
    return row["lang"] if row and row["lang"] else None


def set_user_lang(user_id: int, lang: str) -> None:
    with _lock:
        con().execute("UPDATE users SET lang=? WHERE user_id=?", (lang, user_id))
        con().commit()


def is_fresh(user_id: int) -> bool:
    """Chưa từng thấy menu chính = người mới (dù đã lưu lang theo Telegram)."""
    row = con().execute("SELECT seen FROM users WHERE user_id=?", (user_id,)).fetchone()
    return not row or not (row["seen"] or 0)


def mark_seen(user_id: int) -> None:
    with _lock:
        con().execute("UPDATE users SET seen=1 WHERE user_id=?", (user_id,))
        con().commit()


def add_points(user_id: int, n: int) -> int:
    with _lock:
        con().execute("UPDATE users SET points = points + ? WHERE user_id=?", (n, user_id))
        con().commit()
    row = get_user(user_id)
    return row["points"] if row else 0


def spend(user_id: int, n: int) -> bool:
    """Trừ điểm. Trả False nếu không đủ (không âm)."""
    c = con()
    with _lock:
        row = c.execute("SELECT points FROM users WHERE user_id=?", (user_id,)).fetchone()
        if not row or row["points"] < n:
            return False
        c.execute(
            "UPDATE users SET points = points - ?, used_today = used_today + ?, used_total = used_total + ? "
            "WHERE user_id=?",
            (n, n, n, user_id),
        )
        c.commit()
    return True


def stats(user_id: int) -> dict:
    row = ensure_user(user_id)
    valid = row["valid"] or 0
    goal = max(1, config.INVITE_GOAL)
    return {
        "points": row["points"],
        "used_today": row["used_today"],
        "used_total": row["used_total"],
        "invited": row["invited"] or 0,
        "valid": valid,
        "goal": goal,
        "percent": round(valid / goal * 100),
        "can_daily": row["last_daily"] != today(),
        "next_daily": "hôm nay" if row["last_daily"] != today() else "ngày mai",
        "msg_count": row["msg_count"] or 0,
    }


def claim_daily(user_id: int) -> tuple[bool, int]:
    c = con()
    with _lock:
        row = c.execute("SELECT last_daily FROM users WHERE user_id=?", (user_id,)).fetchone()
        if row and row["last_daily"] == today():
            return False, 0
        c.execute(
            "UPDATE users SET last_daily=?, points = points + ? WHERE user_id=?",
            (today(), config.DAILY_GIFT_POINTS, user_id),
        )
        c.commit()
    return True, config.DAILY_GIFT_POINTS


# ---------------------------------------------------------------- state

def set_state(user_id: int, state: str, data: dict | None = None) -> None:
    with _lock:
        con().execute(
            "UPDATE users SET state=?, state_data=?, state_at=? WHERE user_id=?",
            (state, json.dumps(data or {}, ensure_ascii=False), now(), user_id),
        )
        con().commit()


def get_state(user_id: int) -> tuple[str | None, dict]:
    row = con().execute("SELECT state, state_data, state_at FROM users WHERE user_id=?", (user_id,)).fetchone()
    if not row or not row["state"]:
        return None, {}
    try:
        age = (dt.datetime.now(TZ) - dt.datetime.fromisoformat(row["state_at"])).total_seconds()
    except (TypeError, ValueError):
        age = 0
    if age > config.STATE_TIMEOUT:
        clear_state(user_id)
        return None, {}
    try:
        data = json.loads(row["state_data"] or "{}")
    except json.JSONDecodeError:
        data = {}
    return row["state"], data


def clear_state(user_id: int) -> None:
    with _lock:
        con().execute(
            "UPDATE users SET state=NULL, state_data=NULL, state_at=NULL WHERE user_id=?", (user_id,)
        )
        con().commit()


# ---------------------------------------------------------------- messages / files

def add_message(user_id: int, role: str, content: str, scope: str = "chat") -> None:
    with _lock:
        con().execute(
            "INSERT INTO messages(user_id, scope, role, content, ts) VALUES (?,?,?,?,?)",
            (user_id, scope, role, content[:8000], now()),
        )
        con().commit()


def history(user_id: int, limit: int = 12) -> list[dict]:
    rows = con().execute(
        "SELECT role, content FROM messages WHERE user_id=? AND scope='chat' ORDER BY id DESC LIMIT ?",
        (user_id, limit),
    ).fetchall()
    return [{"role": r["role"], "content": r["content"]} for r in reversed(rows)]


def clear_chat(user_id: int) -> int:
    with _lock:
        n = con().execute("DELETE FROM messages WHERE user_id=? AND scope='chat'", (user_id,)).rowcount
        con().commit()
    return n


def add_file(user_id: int, name: str, path: str) -> None:
    with _lock:
        con().execute(
            "INSERT INTO files(user_id, name, path, ts) VALUES (?,?,?,?)", (user_id, name, path, now())
        )
        con().commit()


def files(user_id: int) -> list[dict]:
    return [
        {"name": r["name"], "path": r["path"], "ts": r["ts"]}
        for r in con().execute("SELECT name, path, ts FROM files WHERE user_id=?", (user_id,)).fetchall()
    ]


def clear_files(user_id: int) -> int:
    with _lock:
        n = con().execute("DELETE FROM files WHERE user_id=?", (user_id,)).rowcount
        con().commit()
    return n


# ---------------------------------------------------------------- invites

def add_invite(inviter_id: int, invitee_id: int) -> bool:
    if not inviter_id or inviter_id == invitee_id:
        return False
    c = con()
    with _lock:
        exists = c.execute("SELECT 1 FROM invites WHERE invitee_id=?", (invitee_id,)).fetchone()
        if exists:
            return False
        c.execute(
            "INSERT INTO invites(invitee_id, inviter_id, created) VALUES (?,?,?)",
            (invitee_id, inviter_id, now()),
        )
        c.execute("UPDATE users SET invited = invited + 1 WHERE user_id=?", (inviter_id,))
        c.commit()
    return True


def bump_msg_count(user_id: int) -> int:
    with _lock:
        con().execute("UPDATE users SET msg_count = msg_count + 1 WHERE user_id=?", (user_id,))
        con().commit()
    row = get_user(user_id)
    return (row["msg_count"] if row else 0) or 0


def try_validate_invite(user_id: int, min_messages: int) -> tuple[int, bool]:
    """Người được mời đã 'dùng thật' chưa? Trả (inviter_id, just_validated)."""
    c = con()
    with _lock:
        row = c.execute(
            "SELECT i.inviter_id, i.valid, u.msg_count FROM invites i "
            "JOIN users u ON u.user_id = i.invitee_id WHERE i.invitee_id=?",
            (user_id,),
        ).fetchone()
        if not row or row["valid"]:
            return (row["inviter_id"] if row else 0), False
        if (row["msg_count"] or 0) < min_messages:
            return row["inviter_id"], False
        inviter = row["inviter_id"]
        c.execute("UPDATE invites SET valid=1 WHERE invitee_id=?", (user_id,))
        c.execute("UPDATE users SET valid = valid + 1 WHERE user_id=?", (inviter,))
        c.commit()
    return inviter, True


# ---------------------------------------------------------------- groups

def ensure_group(chat_id: int, title: str = "") -> sqlite3.Row:
    c = con()
    with _lock:
        row = c.execute("SELECT * FROM groups WHERE chat_id=?", (chat_id,)).fetchone()
        if row is None:
            c.execute(
                "INSERT INTO groups(chat_id, title, day) VALUES (?,?,?)", (chat_id, title or "", today())
            )
            c.commit()
            row = c.execute("SELECT * FROM groups WHERE chat_id=?", (chat_id,)).fetchone()
        elif title and row["title"] != title:
            c.execute("UPDATE groups SET title=? WHERE chat_id=?", (title, chat_id))
            c.commit()
            row = c.execute("SELECT * FROM groups WHERE chat_id=?", (chat_id,)).fetchone()
    return row


def get_group_lang(chat_id: int) -> str:
    row = con().execute("SELECT lang FROM groups WHERE chat_id=?", (chat_id,)).fetchone()
    return (row["lang"] if row and row["lang"] else "vi") or "vi"


def set_group_lang(chat_id: int, lang: str) -> None:
    with _lock:
        con().execute("UPDATE groups SET lang=? WHERE chat_id=?", (lang, chat_id))
        con().commit()


def group_get(chat_id: int, field: str, default=None):
    row = ensure_group(chat_id)
    val = row[field] if field in row.keys() else None
    return default if val in (None, "") else val


def group_set(chat_id: int, field: str, value) -> None:
    if field not in {"welcome", "rules", "banwords", "antispam", "lang"}:
        raise ValueError(f"field không hợp lệ: {field}")
    with _lock:
        con().execute(f"UPDATE groups SET {field}=? WHERE chat_id=?", (value, chat_id))
        con().commit()


def group_bump(chat_id: int, field: str, n: int = 1) -> None:
    if field not in {"msgs_today", "msgs_total", "banned_cnt", "spam_cnt"}:
        raise ValueError(f"field không hợp lệ: {field}")
    c = con()
    with _lock:
        row = c.execute("SELECT day FROM groups WHERE chat_id=?", (chat_id,)).fetchone()
        if row and row["day"] != today():
            c.execute(
                "UPDATE groups SET msgs_today = 0, day=? WHERE chat_id=?", (today(), chat_id)
            )
        c.execute(f"UPDATE groups SET {field} = {field} + ? WHERE chat_id=?", (n, chat_id))
        c.commit()


def group_stats(chat_id: int) -> dict:
    row = ensure_group(chat_id)
    return {
        "members": 0,  # bot tự đếm khi cần, tránh gọi API mỗi lần mở màn
        "msgs_today": row["msgs_today"] or 0,
        "msgs_total": row["msgs_total"] or 0,
        "banned": row["banned_cnt"] or 0,
        "spam": row["spam_cnt"] or 0,
        "antispam": bool(row["antispam"]),
        "lang": row["lang"] or "vi",
        "title": row["title"] or "",
    }


# ---------------------------------------------------------------- tickets / topups

def create_ticket(user_id: int, text: str) -> int:
    c = con()
    with _lock:
        cur = c.execute(
            "INSERT INTO tickets(user_id, text, ts) VALUES (?,?,?)", (user_id, text[:2000], now())
        )
        c.commit()
    return int(cur.lastrowid)


def create_topup(user_id: int, pkg: str, amount: str, points: int) -> int:
    c = con()
    with _lock:
        cur = c.execute(
            "INSERT INTO topups(user_id, pkg, amount, points, ts) VALUES (?,?,?,?,?)",
            (user_id, pkg, amount, points, now()),
        )
        c.commit()
    return int(cur.lastrowid)


def wipe_user(user_id: int) -> dict:
    """Xoá thật: chat + file + memory. Không đụng điểm (điểm là tài sản, xoá riêng)."""
    from core import memory  # Ring 3

    with _lock:
        chat = clear_chat(user_id)
        fl = clear_files(user_id)
        con().execute("UPDATE users SET state=NULL, state_data=NULL, state_at=NULL WHERE user_id=?", (user_id,))
        con().commit()
    mem = memory.wipe(user_id)
    return {"chat": chat, "files": fl, "memory": mem}


# ---------------------------------------------------------------- persons (/teach)

PERSON_FIELDS = ("full_name", "dob", "cccd", "phone", "address", "note")


def person_upsert(owner_id: int, name: str, **fields) -> int:
    """Ghi hồ sơ theo (owner_id, name). Trường rỗng/Không truyền thì GIỮ giá trị cũ.

    Cố ý merge chứ không ghi đè cả dòng: /teach nhiều lần để bổ sung từng trường là
    cách dùng thật (lần 1 tên, lần 2 CCCD...), ghi đè sẽ xoá mất dữ liệu cũ.
    """
    name = (name or "").strip()
    if not name:
        raise ValueError("name rỗng")
    c = con()
    now = globals()["now"]()
    row = c.execute(
        "SELECT id FROM persons WHERE owner_id=? AND lower(name)=lower(?)", (owner_id, name)
    ).fetchone()
    clean = {}
    for f in PERSON_FIELDS:
        v = fields.get(f)
        if v is None:
            continue
        v = str(v).strip()
        if v == "":
            continue
        clean[f] = v
    if row:
        pid = row[0]
        if clean:
            sets = ", ".join(f"{k}=?" for k in clean)
            c.execute(
                f"UPDATE persons SET {sets}, updated=? WHERE id=?",
                (*clean.values(), now, pid),
            )
            c.commit()
        return pid
    cur = c.execute(
        "INSERT INTO persons(owner_id, name, full_name, dob, cccd, phone, address, note, created, updated) "
        "VALUES (?,?,?,?,?,?,?,?,?,?)",
        (
            owner_id, name,
            clean.get("full_name", ""), clean.get("dob", ""), clean.get("cccd", ""),
            clean.get("phone", ""), clean.get("address", ""), clean.get("note", ""),
            now, now,
        ),
    )
    c.commit()
    return cur.lastrowid


def person_get(owner_id: int, name: str) -> dict | None:
    c = con()
    r = c.execute(
        "SELECT id, name, full_name, dob, cccd, phone, address, note, created, updated "
        "FROM persons WHERE owner_id=? AND lower(name)=lower(?)",
        (owner_id, (name or "").strip()),
    ).fetchone()
    return dict(r) if r else None


def person_search(owner_id: int, query: str = "", limit: int = 10) -> list[dict]:
    """Tìm gần đúng: khớp name hoặc full_name (LIKE). Rỗng = lấy mới nhất."""
    c = con()
    q = (query or "").strip()
    if q:
        like = f"%{q}%"
        rows = c.execute(
            "SELECT id, name, full_name, dob, cccd, phone, address, note, created, updated "
            "FROM persons WHERE owner_id=? AND (name LIKE ? OR full_name LIKE ? OR phone LIKE ?) "
            "ORDER BY updated DESC, id DESC LIMIT ?",
            (owner_id, like, like, like, limit),
        ).fetchall()
    else:
        rows = c.execute(
            "SELECT id, name, full_name, dob, cccd, phone, address, note, created, updated "
            "FROM persons WHERE owner_id=? ORDER BY updated DESC, id DESC LIMIT ?",
            (owner_id, limit),
        ).fetchall()
    return [dict(r) for r in rows]


def person_delete(owner_id: int, name: str) -> int:
    c = con()
    cur = c.execute(
        "DELETE FROM persons WHERE owner_id=? AND lower(name)=lower(?)", (owner_id, (name or "").strip())
    )
    c.commit()
    return cur.rowcount


def persons_count(owner_id: int) -> int:
    c = con()
    return c.execute("SELECT COUNT(*) FROM persons WHERE owner_id=?", (owner_id,)).fetchone()[0]
