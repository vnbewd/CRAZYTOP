# -*- coding: utf-8 -*-
"""core/turnlog.py — TURN LOG v2 (schema) cho CRAZYTOP.

Thay cho cách ghi `data/telemetry.jsonl` cũ. File cũ chỉ có 1 dòng JSON phẳng:
không có turn_id/session, không biết câu trả lời do route nào, không gắn được
phản ứng của người dùng ở lượt sau, nhét cả system prompt 10–20KB vào từng mẫu,
và `trainable` bị chốt cứng lúc ghi (đổi ngưỡng là dữ liệu cũ sai theo).

v2 sửa đúng mấy chỗ đó:

  1. Mỗi lượt = 1 dòng có `turn_id` + `session_id` + `chat_hash`
     → nối được lượt trước/lượt sau, biết người dùng có hỏi lại / chửi / khen.
  2. Có `route` / `skills` / `task` / `provider` / `model` / `model_fp`
     → train router và lọc theo mảng, không phải đoán.
  3. System prompt chỉ lưu `ring0_sha` + `ring0_len` (+ hash của prompt ghép)
     → biết mẫu sinh ra dưới prompt nào, mà không phình file 20KB/dòng.
  4. `signals` (json) + `status` / `drop_reason`
     → tín hiệu chất lượng miễn phí: user chửi nhẹ, hỏi lại, khen, bỏ đi.
  5. `label` / `label_score` / `label_source` / `labeled_at`
     → chấm điểm offline bằng model mạnh, không chấm realtime.
  6. `split` / `export_batch` / `exported_at`
     → mỗi lần xuất dataset là 1 batch có tên, train/val/holdout không lẫn.
  7. `quality` là điểm thô, `trainable` KHÔNG lưu — export mới quyết định
     theo ngưỡng hiện tại (đổi ngưỡng không phải viết lại lịch sử).

Kho dữ liệu: SQLite `data/turnlog.sqlite3` (+ file soi nhanh `data/turnlog.jsonl`).
Không đụng `data/bot.sqlite3` và không đụng `messages` của bot.

Nguyên tắc: MỌI HÀM Ở ĐÂY KHÔNG ĐƯỢC NÉM LỖI. Log hỏng không được làm chết chat.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterable

SCHEMA = "ct-turn/2"
ROOT = Path(__file__).resolve().parent.parent
DB_PATH = Path(os.getenv("CRAZYTOP_TURNLOG_DB") or ROOT / "data" / "turnlog.sqlite3")
JSONL_PATH = Path(os.getenv("CRAZYTOP_TURNLOG_JSONL") or ROOT / "data" / "turnlog.jsonl")

ENABLED = os.getenv("CRAZYTOP_TURNLOG", "1") not in {"0", "false", "no"}
# 0 = chỉ lưu hash/độ dài, không lưu nội dung (dùng khi khách không cho lưu chữ)
STORE_TEXT = os.getenv("CRAZYTOP_TURNLOG_TEXT", "1") not in {"0", "false", "no"}
MIN_QUALITY = float(os.getenv("CRAZYTOP_TURNLOG_MIN_QUALITY", "0.55"))
MAX_PROMPT_CHARS = 8000
MAX_ANSWER_CHARS = 12000
SALT_FILE = ROOT / "data" / ".turnlog_salt"

# ------------------------------------------------------------------ DDL

DDL = """
CREATE TABLE IF NOT EXISTS turns (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    turn_id       TEXT NOT NULL UNIQUE,
    ts            REAL NOT NULL,
    ts_iso        TEXT NOT NULL,
    schema        TEXT NOT NULL,
    session_id    TEXT NOT NULL DEFAULT '',
    chat_hash     TEXT NOT NULL DEFAULT '',
    role_src      TEXT NOT NULL DEFAULT 'api',   -- api | telegram | group | cli
    lang          TEXT NOT NULL DEFAULT '',
    task          TEXT NOT NULL DEFAULT '',
    route         TEXT NOT NULL DEFAULT '',      -- local | cloud:<p> | skill:<name> | tool:<name>
    provider      TEXT NOT NULL DEFAULT '',
    model         TEXT NOT NULL DEFAULT '',
    model_fp      TEXT NOT NULL DEFAULT '',
    skills        TEXT NOT NULL DEFAULT '[]',
    ring0_sha     TEXT NOT NULL DEFAULT '',
    ring0_len     INTEGER NOT NULL DEFAULT 0,
    prompt_sha    TEXT NOT NULL DEFAULT '',      -- sha của prompt ghép đầy đủ (để biết lệch template)
    prompt_text   TEXT NOT NULL DEFAULT '',
    answer_text   TEXT NOT NULL DEFAULT '',
    prompt_chars  INTEGER NOT NULL DEFAULT 0,
    answer_chars  INTEGER NOT NULL DEFAULT 0,
    answer_words  INTEGER NOT NULL DEFAULT 0,
    tok_prompt    INTEGER NOT NULL DEFAULT 0,
    tok_answer    INTEGER NOT NULL DEFAULT 0,
    ttft_ms       REAL,
    total_ms      REAL,
    tools         TEXT NOT NULL DEFAULT '[]',
    tool_ok       INTEGER NOT NULL DEFAULT 0,
    tool_err      INTEGER NOT NULL DEFAULT 0,
    quality       REAL NOT NULL DEFAULT 0,
    q_reasons     TEXT NOT NULL DEFAULT '[]',
    simhash       TEXT NOT NULL DEFAULT '',
    pii_masked    INTEGER NOT NULL DEFAULT 0,
    text_stored   INTEGER NOT NULL DEFAULT 1,
    signals       TEXT NOT NULL DEFAULT '{}',
    label         TEXT NOT NULL DEFAULT '',
    label_score   REAL,
    label_source  TEXT NOT NULL DEFAULT '',
    label_model   TEXT NOT NULL DEFAULT '',
    labeled_at    TEXT NOT NULL DEFAULT '',
    split         TEXT NOT NULL DEFAULT 'none',   -- none | train | val | holdout
    status        TEXT NOT NULL DEFAULT 'open',   -- open | closed | dropped
    drop_reason   TEXT NOT NULL DEFAULT '',
    export_batch  TEXT NOT NULL DEFAULT '',
    exported_at   TEXT NOT NULL DEFAULT '',
    meta          TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_turn_ts      ON turns(ts);
CREATE INDEX IF NOT EXISTS idx_turn_session ON turns(session_id, ts);
CREATE INDEX IF NOT EXISTS idx_turn_chat    ON turns(chat_hash, ts);
CREATE INDEX IF NOT EXISTS idx_turn_status  ON turns(status, ts);
CREATE INDEX IF NOT EXISTS idx_turn_task    ON turns(task);
CREATE INDEX IF NOT EXISTS idx_turn_lang    ON turns(lang);
CREATE INDEX IF NOT EXISTS idx_turn_batch   ON turns(export_batch);
CREATE INDEX IF NOT EXISTS idx_turn_hash    ON turns(simhash);
"""

# ------------------------------------------------------------------ CHE DỮ LIỆU

_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\b(sk-[A-Za-z0-9_\-]{16,})"), "[KEY]"),
    (re.compile(r"\b(gsk_[A-Za-z0-9_\-]{16,})"), "[KEY]"),
    (re.compile(r"\b(csk-[A-Za-z0-9_\-]{16,})"), "[KEY]"),
    (re.compile(r"\b(AIza[A-Za-z0-9_\-]{20,})"), "[KEY]"),
    (re.compile(r"\b(hf_[A-Za-z0-9]{20,})"), "[KEY]"),
    (re.compile(r"\b(xox[baprs]-[A-Za-z0-9\-]{10,})"), "[TOKEN]"),
    (re.compile(r"\b\d{8,12}:[A-Za-z0-9_\-]{30,}\b"), "[TG_TOKEN]"),
    (re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}"), "[JWT]"),
    # key=value / token: ... trong query string hoặc .env
    (re.compile(r"\b([A-Z0-9_]{3,}(?:KEY|TOKEN|SECRET|PASS|PWD|SALT))\s*=\s*\S+"), r"\1=[HIDDEN]"),
    (re.compile(r"(?i)\b(token|api[_-]?key|access[_-]?token|secret|password|passwd|pwd)\s*[=:]\s*\S+"), r"\1=[HIDDEN]"),
    # mật khẩu kiểu người nói
    (re.compile(r"(?i)\b(mật\s*khẩu|mật\s*khấu|password)\s*(là|la|:)\s*\S+"), r"\1: [HIDDEN]"),
    (re.compile(r"\b[\w.+\-]+@[\w\-]+\.[\w.\-]+\b"), "[EMAIL]"),
    # SĐT Việt Nam: 0xxxxxxxxx / +84xxxxxxxxx
    (re.compile(r"(?<!\d)(?:\+84|0)(?:2\d{9}|[35789]\d{8})(?!\d)"), "[PHONE]"),
    # CCCD 12 số / CMND 9 số / thẻ 16 số đứng riêng
    (re.compile(r"(?<!\d)\d{12}(?!\d)"), "[CCCD]"),
    (re.compile(r"(?<!\d)\d{9}(?!\d)"), "[ID9]"),
    (re.compile(r"(?<!\d)(?:\d{4}[ -]?){3}\d{4}(?!\d)"), "[CARD]"),
    (re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b"), "[IP]"),
]


def redact(text: str) -> tuple[str, int]:
    """Che dữ liệu nhạy cảm. Trả (chuỗi đã che, số chỗ đã che)."""
    if not text:
        return "", 0
    out = str(text)
    hits = 0
    for pat, repl in _PATTERNS:
        out, n = pat.subn(repl, out)
        hits += n
    return out, hits


# ------------------------------------------------------------------ TIỆN ÍCH

_VI_CHARS = set("ăâđêôơưàảãáạằẳẵắặầẩẫấậèẻẽéẹềểễếệìỉĩíịòỏõóọồổỗốộờởỡớợùủũúụừửữứựỳỷỹýỵ")
CJK = re.compile(r"[\u4e00-\u9fff]")
WORD = re.compile(r"[0-9a-zA-ZÀ-ỹđ]+", re.IGNORECASE)


def _norm_ws(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip())


def _words(text: str) -> list[str]:
    return WORD.findall(text or "")


def _vi_ratio(text: str) -> float:
    letters = [c for c in text.lower() if c.isalpha()]
    if not letters:
        return 0.0
    return sum(1 for c in letters if c in _VI_CHARS) / len(letters)


def detect_lang(text: str) -> str:
    """vi / en / zh / '' — bản rút gọn, chỉ để đoán khi caller không truyền lang."""
    t = text or ""
    letters = [c for c in t if c.isalpha()]
    if len(letters) < 6:
        return ""
    if len(CJK.findall(t)) / max(1, len(letters)) > 0.25:
        return "zh"
    if _vi_ratio(t) > 0.05:
        return "vi"
    return "en" if _words(t) and len(_words(t)) >= 3 else ""


TASK_RULES: list[tuple[str, re.Pattern[str]]] = [
    ("title_hook", re.compile(r"(\bhook\b|tiêu đề|title|thumbnail|giật tít|3 hook|5 hook)", re.I)),
    ("caption_social", re.compile(r"(caption|hashtag|chú thích|mô tả bài|đăng bài|facebook|tiktok|instagram|threads)", re.I)),
    ("football_stats", re.compile(r"(thống kê|stat|chỉ số|số liệu|tỉ số|bàn thắng|kiến tạo|\bxg\b|chuyển nhượng|đội hình)", re.I)),
    ("pipeline_code", re.compile(r"(ffmpeg|lệnh|đoạn code|viết code|python|script|sửa lỗi|debug|cron|shell)", re.I)),
    ("translate", re.compile(r"(\bdịch\b|translate|sang tiếng|sang english)", re.I)),
    ("research_brief", re.compile(r"(tóm tắt|brief|bóc tách|summary|đọc link|phân tích bài|nghiên cứu)", re.I)),
    ("qa_summary", re.compile(r"(giải thích|explain|là gì|vì sao|tại sao|what is|why)", re.I)),
    ("video_script", re.compile(r"(kịch bản|script|video|clip|reels|shorts|dựng)", re.I)),
]


def infer_task(text: str) -> str:
    for name, rx in TASK_RULES:
        if rx.search(text or ""):
            return name
    return "qa_summary"


def simhash64(text: str) -> str:
    """Simhash 64-bit trên 3-gram ký tự, trả hex (tránh lỗi số âm của SQLite)."""
    t = _norm_ws((text or "").lower())
    if not t:
        return "0" * 16
    tokens = [t[i : i + 3] for i in range(max(1, len(t) - 2))] or [t]
    vec = [0] * 64
    for tok in tokens:
        h = int(hashlib.blake2b(tok.encode("utf-8"), digest_size=8).hexdigest(), 16)
        for b in range(64):
            vec[b] += 1 if (h >> b) & 1 else -1
    out = 0
    for b in range(64):
        if vec[b] > 0:
            out |= 1 << b
    return f"{out:016x}"


def hamming(a: str, b: str) -> int:
    try:
        return bin(int(a, 16) ^ int(b, 16)).count("1")
    except (TypeError, ValueError):
        return 64


def est_tokens(text: str, lang: str = "") -> int:
    """Ước lượng token, đủ để thống kê chi phí (không phải tokenizer thật)."""
    t = text or ""
    if lang == "zh" or len(CJK.findall(t)) > len(t) * 0.2:
        return max(0, int(len(CJK.findall(t)) * 1.0 + len(t) * 0.05))
    return max(0, int(len(_words(t)) * 1.4))


def _salt() -> str:
    s = os.getenv("CRAZYTOP_TURNLOG_SALT", "")
    if s:
        return s
    try:
        if SALT_FILE.exists():
            return SALT_FILE.read_text(encoding="utf-8").strip()
        SALT_FILE.parent.mkdir(parents=True, exist_ok=True)
        s = uuid.uuid4().hex
        SALT_FILE.write_text(s, encoding="utf-8")
        try:
            os.chmod(SALT_FILE, 0o600)
        except OSError:
            pass
        return s
    except OSError:
        return "crazy-default-salt"


def chat_hash(user_id: Any) -> str:
    """Băm user_id + salt. Không bao giờ ghi id thật."""
    if user_id in (None, "", 0):
        return ""
    return hashlib.sha256(f"{_salt()}:{user_id}".encode("utf-8")).hexdigest()[:16]


def _ring0_sha() -> tuple[str, int]:
    """Vân tay Ring 0. Đọc file prompt nếu có; không có thì trả rỗng."""
    for name in ("system_prompt.en.txt", "system_prompt.txt"):
        p = ROOT / "core" / name
        try:
            raw = p.read_bytes()
        except OSError:
            continue
        if raw:
            return hashlib.sha256(raw).hexdigest()[:16], len(raw.decode("utf-8", "ignore"))
    return "", 0


# ------------------------------------------------------------------ CHẤT LƯỢNG

_OPENING_BAD = (
    "chắc chắn rồi", "câu hỏi hay", "xin lỗi", "tất nhiên rồi", "dạ vâng ạ",
    "dưới đây là", "đây là kết quả", "certainly", "of course", "great question",
)
PLACEHOLDER = re.compile(r"(<DÁN NGUYÊN VĂN|TODO|FIXME|lorem ipsum|\[CẦN ĐIỀN\]|\[điền\])", re.I)


def repetition_ratio(text: str, n: int = 4) -> float:
    toks = _words(text)
    if len(toks) < n * 3:
        return 0.0
    grams = [tuple(toks[i : i + n]) for i in range(len(toks) - n + 1)]
    return 1.0 - (len(set(grams)) / len(grams))


def quality_of(
    user_text: str,
    answer: str,
    *,
    lang: str = "vi",
    tool_trace: list[dict[str, Any]] | None = None,
    provider: str = "local",
) -> tuple[float, list[str]]:
    """Điểm thô 0..1 + lý do bị trừ. Điểm này KHÔNG phải phán quyết cuối."""
    reasons: list[str] = []
    score = 1.0
    a = _norm_ws(answer)
    u = _norm_ws(user_text)

    if not a:
        return 0.0, ["rỗng"]
    if len(a) < 25:
        score -= 0.5
        reasons.append("quá ngắn")
    if len(a) > 6000:
        score -= 0.2
        reasons.append("quá dài")
    na, nu = _normal(a), _normal(u)
    if len(nu) > 20 and (na.startswith(nu) or nu.startswith(na)):
        score -= 0.2
        reasons.append("nhắc lại yêu cầu")

    low = a.lower()
    for bad in _OPENING_BAD:
        if low.startswith(bad):
            score -= 0.15
            reasons.append(f"mở bài xấu: {bad}")
            break
    if PLACEHOLDER.search(a):
        score -= 0.25
        reasons.append("còn placeholder")

    if lang == "vi" and _vi_ratio(a) < 0.05 and len(_words(a)) > 8:
        score -= 0.3
        reasons.append("không phải tiếng Việt")
    if lang == "en" and _vi_ratio(a) > 0.25:
        score -= 0.2
        reasons.append("lẫn tiếng Việt")
    if lang == "zh" and not CJK.search(a):
        score -= 0.3
        reasons.append("không phải tiếng Trung")

    claims = ("đã kiểm tra", "đã xem", "đã tải", "đã mở link", "đã truy cập", "i checked", "i visited")
    if any(c in low for c in claims) and not tool_trace:
        score -= 0.35
        reasons.append("nhận đã dùng tool nhưng không có tool")
    if tool_trace and any(not t.get("ok") for t in tool_trace):
        if not any(k in low for k in ("không có dữ liệu", "lỗi", "không lấy được", "không tìm thấy")):
            score -= 0.2
            reasons.append("tool lỗi nhưng không nói rõ")

    rep = repetition_ratio(a)
    if rep > 0.3:
        score -= 0.2
        reasons.append(f"lặp {rep:.0%}")

    if provider not in ("local", "") and not a:
        score = 0.0
        reasons.append("rỗng")
    return max(0.0, min(1.0, round(score, 3))), reasons


def _normal(text: str) -> str:
    t = (text or "").lower()
    t = re.sub(r"[^0-9a-zà-ỹđ\s]", " ", t)
    return re.sub(r"\s+", " ", t).strip()


# ------------------------------------------------------------------ TÍN HIỆU LƯỢT SAU

CORRECTION = re.compile(
    r"(sai rồi|sai bét|sai r\b|không đúng|ko đúng|k đúng|chưa đúng|không phải|"
    r"sửa lại|làm lại|trả lời lại|đọc lại|dở quá|tệ quá|vô dụng|nhảm|"
    r"\bwrong\b|\bincorrect\b|not right|try again|redo|bad answer)",
    re.I,
)
THANKS = re.compile(r"(\bcảm ơn\b|thank you|thanks|tks|hay quá|chuẩn rồi|đúng rồi|ok bạn|ngon)", re.I)
CONFUSED = re.compile(r"^(\?+|hả\??|sao\??|what\??|huh\??|\?\?\?)$", re.I)


def classify_followup(next_user_text: str, prev_prompt: str) -> dict[str, Any]:
    """Đọc lượt kế tiếp của người dùng để đoán lượt trước tốt hay tệ."""
    t = _norm_ws(next_user_text)
    if not t:
        return {}
    out: dict[str, Any] = {}
    if CORRECTION.search(t) and len(t) < 200:
        out["corrected"] = True
    if THANKS.search(t) and len(t) < 200:
        out["thanked"] = True
    if CONFUSED.match(t):
        out["confused"] = True
    if prev_prompt and len(t) > 8:
        if hamming(simhash64(t), simhash64(prev_prompt)) <= 6:
            out["reask"] = True
    if not out:
        out["moved_on"] = True
    return out


# ------------------------------------------------------------------ KẾT NỐI

def _connect(db_path: Path | None = None) -> sqlite3.Connection:
    path = Path(db_path or DB_PATH)
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(path), timeout=5.0)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=NORMAL")
    con.executescript(DDL)
    return con


@contextmanager
def _db(db_path: Path | None = None):
    """Mở kết nối và ĐÓNG thật sau khi dùng (sqlite3 `with con` chỉ commit)."""
    con = _connect(db_path)
    try:
        yield con
    finally:
        con.close()


def init(db_path: Path | None = None) -> dict[str, Any]:
    try:
        with _db(db_path) as con:
            n = con.execute("SELECT COUNT(*) FROM turns").fetchone()[0]
        return {"ok": True, "db": str(db_path or DB_PATH), "turns": n, "schema": SCHEMA}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


def _iso(ts: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(ts))


def _j(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


# ------------------------------------------------------------------ GHI

def log_turn(
    *,
    user_text: str,
    answer: str,
    lang: str = "",
    provider: str = "local",
    model: str = "",
    ttft_ms: float | None = None,
    total_ms: float | None = None,
    skills: Iterable[str] | None = None,
    tool_trace: list[dict[str, Any]] | None = None,
    system_prompt: str = "",
    user_id: Any = None,
    session_id: str = "",
    route: str = "",
    task: str | None = None,
    role_src: str = "api",
    meta: dict[str, Any] | None = None,
    ts: float | None = None,
    db_path: Path | None = None,
    jsonl: bool = True,
) -> dict[str, Any]:
    """Ghi 1 lượt. Không ném lỗi. Trả {"ok":..., "turn_id":..., ...}.

    `ts`: chỉ dùng khi migrate dữ liệu cũ (giữ đúng thời điểm gốc).
    """
    if not ENABLED:
        return {"ok": False, "skipped": "disabled"}
    try:
        ts = float(ts or time.time())
        lang = (lang or detect_lang(answer) or detect_lang(user_text) or "vi").lower()
        if lang not in ("vi", "en", "zh"):
            lang = "vi"

        p_text, p_hits = redact(_norm_ws(user_text))
        a_text, a_hits = redact(_norm_ws(answer))
        q, reasons = quality_of(user_text, answer, lang=lang, tool_trace=tool_trace, provider=provider)

        ring0_sha, ring0_len = _ring0_sha()
        prompt_sha = (
            hashlib.sha256(system_prompt.encode("utf-8")).hexdigest()[:16] if system_prompt else ""
        )
        tools = [
            {
                "name": str(t.get("name", ""))[:40],
                "ok": bool(t.get("ok")),
                "ms": round(float(t.get("ms", 0) or 0), 1) if t.get("ms") else None,
                "err": str(t.get("err", ""))[:80] if t.get("err") else "",
            }
            for t in (tool_trace or [])
        ][:20]

        chash = chat_hash(user_id)
        sid = session_id or (f"{chash or 'anon'}:{time.strftime('%Y%m%d', time.localtime(ts))}")
        turn_id = uuid.uuid4().hex
        skills_list = [str(s)[:40] for s in (skills or [])][:8]
        task_name = (task or infer_task(user_text)).strip()

        row = {
            "turn_id": turn_id,
            "ts": ts,
            "ts_iso": _iso(ts),
            "schema": SCHEMA,
            "session_id": sid,
            "chat_hash": chash,
            "role_src": role_src,
            "lang": lang,
            "task": task_name,
            "route": route or (f"cloud:{provider}" if provider not in ("local", "") else "local"),
            "provider": provider or "",
            "model": model or "",
            "model_fp": f"{provider or '?'}:{model or '?'}",
            "skills": _j(skills_list),
            "ring0_sha": ring0_sha,
            "ring0_len": ring0_len,
            "prompt_sha": prompt_sha,
            "prompt_text": (p_text[:MAX_PROMPT_CHARS] if STORE_TEXT else ""),
            "answer_text": (a_text[:MAX_ANSWER_CHARS] if STORE_TEXT else ""),
            "prompt_chars": len(p_text),
            "answer_chars": len(a_text),
            "answer_words": len(_words(a_text)),
            "tok_prompt": est_tokens(p_text, lang),
            "tok_answer": est_tokens(a_text, lang),
            "ttft_ms": ttft_ms,
            "total_ms": total_ms,
            "tools": _j(tools),
            "tool_ok": sum(1 for t in tools if t["ok"]),
            "tool_err": sum(1 for t in tools if not t["ok"]),
            "quality": q,
            "q_reasons": _j(reasons),
            "simhash": simhash64(a_text),
            "pii_masked": p_hits + a_hits,
            "text_stored": 1 if STORE_TEXT else 0,
            "signals": "{}",
            "meta": _j(meta or {}),
        }

        cols = ", ".join(row)
        marks = ", ".join("?" for _ in row)
        with _db(db_path) as con:
            con.execute(f"INSERT INTO turns ({cols}) VALUES ({marks})", tuple(row.values()))
            con.commit()

        if jsonl:
            try:
                JSONL_PATH.parent.mkdir(parents=True, exist_ok=True)
                with JSONL_PATH.open("a", encoding="utf-8") as f:
                    f.write(json.dumps(row, ensure_ascii=False) + "\n")
            except OSError:
                pass

        return {
            "ok": True,
            "turn_id": turn_id,
            "session_id": sid,
            "quality": q,
            "reasons": reasons,
            "trainable": q >= MIN_QUALITY,
            "pii_masked": row["pii_masked"],
        }
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


# ------------------------------------------------------------------ ĐÓNG LƯỢT / GẮN TÍN HIỆU

def _last_open(con: sqlite3.Connection, session_id: str = "", chat_hash_: str = "") -> sqlite3.Row | None:
    if session_id:
        return con.execute(
            "SELECT * FROM turns WHERE session_id=? AND status='open' ORDER BY ts DESC LIMIT 1",
            (session_id,),
        ).fetchone()
    if chat_hash_:
        return con.execute(
            "SELECT * FROM turns WHERE chat_hash=? AND status='open' ORDER BY ts DESC LIMIT 1",
            (chat_hash_,),
        ).fetchone()
    return con.execute("SELECT * FROM turns WHERE status='open' ORDER BY ts DESC LIMIT 1").fetchone()


def close_turn(turn_id: str, next_user_text: str = "", db_path: Path | None = None) -> dict[str, Any]:
    """Đóng 1 lượt và gắn tín hiệu từ lượt kế tiếp (nếu có)."""
    try:
        with _db(db_path) as con:
            row = con.execute("SELECT * FROM turns WHERE turn_id=?", (turn_id,)).fetchone()
            if row is None:
                return {"ok": False, "error": "không thấy turn_id"}
            sig = dict(json.loads(row["signals"] or "{}"))
            if next_user_text:
                sig.update(classify_followup(next_user_text, row["prompt_text"] or ""))
                sig["followup_at"] = _iso(time.time())
            status = "closed"
            drop = row["drop_reason"] or ""
            if sig.get("corrected") or sig.get("reask"):
                drop = drop or ("user_corrected" if sig.get("corrected") else "user_reask")
            con.execute(
                "UPDATE turns SET status=?, signals=?, drop_reason=? WHERE turn_id=?",
                (status, _j(sig), drop, turn_id),
            )
            con.commit()
        return {"ok": True, "turn_id": turn_id, "signals": sig, "drop_reason": drop}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


def close_open_turns(
    *, session_id: str = "", chat_hash_: str = "", user_id: Any = None,
    next_user_text: str = "", db_path: Path | None = None,
) -> dict[str, Any]:
    """Gọi ở ĐẦU mỗi lượt mới: đóng lượt đang mở của phiên này + gắn phản ứng.

    session_id ưu tiên; không có thì dùng chat_hash của user_id.
    """
    try:
        ch = chat_hash_ or chat_hash(user_id)
        with _db(db_path) as con:
            row = _last_open(con, session_id, ch)
            if row is None:
                return {"ok": True, "closed": 0}
            turn_id = row["turn_id"]
        res = close_turn(turn_id, next_user_text=next_user_text, db_path=db_path)
        return {"ok": True, "closed": 1, "turn_id": turn_id, **(res if res.get("ok") else {})}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


def set_signal(turn_id: str, **signals: Any) -> dict[str, Any]:
    """Gắn tay 1 tín hiệu, vd set_signal(tid, thumbs=1) hoặc edited=True."""
    try:
        with _db() as con:
            row = con.execute("SELECT signals FROM turns WHERE turn_id=?", (turn_id,)).fetchone()
            if row is None:
                return {"ok": False, "error": "không thấy turn_id"}
            sig = dict(json.loads(row["signals"] or "{}"))
            sig.update(signals)
            con.execute("UPDATE turns SET signals=? WHERE turn_id=?", (_j(sig), turn_id))
            con.commit()
        return {"ok": True, "signals": sig}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


def label_turn(
    turn_id: str, score: float, *, label: str = "", source: str = "auto-strong",
    model: str = "", db_path: Path | None = None,
) -> dict[str, Any]:
    """Gắn nhãn offline (model mạnh chấm), KHÔNG chấm realtime trong lúc chat."""
    try:
        with _db(db_path) as con:
            con.execute(
                "UPDATE turns SET label=?, label_score=?, label_source=?, label_model=?, labeled_at=? WHERE turn_id=?",
                (label, float(score), source, model, _iso(time.time()), turn_id),
            )
            con.commit()
        return {"ok": True}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


def set_split(turn_ids: Iterable[str], split: str = "train") -> dict[str, Any]:
    if split not in ("none", "train", "val", "holdout"):
        return {"ok": False, "error": "split không hợp lệ"}
    try:
        ids = list(turn_ids)
        with _db() as con:
            con.executemany("UPDATE turns SET split=? WHERE turn_id=?", [(split, t) for t in ids])
            con.commit()
        return {"ok": True, "n": len(ids), "split": split}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


def drop_turn(turn_id: str, reason: str = "manual") -> dict[str, Any]:
    try:
        with _db() as con:
            con.execute(
                "UPDATE turns SET status='dropped', drop_reason=? WHERE turn_id=?",
                (reason[:60], turn_id),
            )
            con.commit()
        return {"ok": True}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


def prune(days: int = 90, keep_labeled: bool = True) -> dict[str, Any]:
    """Xoá lượt cũ. Mặc định giữ lượt đã gắn nhãn / holdout."""
    cutoff = time.time() - days * 86400
    sql = "DELETE FROM turns WHERE ts < ? AND status != 'open'"
    if keep_labeled:
        sql += " AND label_score IS NULL AND split != 'holdout'"
    try:
        with _db() as con:
            n = con.execute(sql, (cutoff,)).rowcount
            con.commit()
            con.execute("VACUUM")
        return {"ok": True, "deleted": n, "days": days}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


# ------------------------------------------------------------------ ĐỌC

def iter_turns(
    *, since: float | None = None, until: float | None = None,
    status: tuple[str, ...] = ("closed",), lang: str = "", task: str = "",
    min_quality: float = 0.0, batch: str | None = None,
    limit: int = 0, db_path: Path | None = None,
) -> Iterable[dict[str, Any]]:
    sql = "SELECT * FROM turns WHERE 1=1"
    args: list[Any] = []
    if status:
        sql += f" AND status IN ({','.join('?' for _ in status)})"
        args.extend(status)
    if since:
        sql += " AND ts >= ?"
        args.append(since)
    if until:
        sql += " AND ts <= ?"
        args.append(until)
    if lang:
        sql += " AND lang = ?"
        args.append(lang)
    if task:
        sql += " AND task = ?"
        args.append(task)
    if min_quality:
        sql += " AND quality >= ?"
        args.append(min_quality)
    if batch is not None:
        sql += " AND export_batch = ?"
        args.append(batch)
    sql += " ORDER BY ts ASC"
    if limit:
        sql += f" LIMIT {int(limit)}"
    with _db(db_path) as con:
        for row in con.execute(sql, args):
            d = dict(row)
            for k, empty in (("skills", []), ("tools", []), ("q_reasons", []), ("signals", {}), ("meta", {})):
                raw = d.get(k)
                try:
                    d[k] = json.loads(raw) if raw else empty
                except (json.JSONDecodeError, TypeError):
                    d[k] = empty
            yield d


def stats(db_path: Path | None = None) -> dict[str, Any]:
    try:
        with _db(db_path) as con:
            total = con.execute("SELECT COUNT(*) FROM turns").fetchone()[0]
            by_status = {r["status"]: r["n"] for r in con.execute(
                "SELECT status, COUNT(*) n FROM turns GROUP BY status")}
            by_lang = {r["lang"]: r["n"] for r in con.execute(
                "SELECT lang, COUNT(*) n FROM turns GROUP BY lang")}
            by_task = {r["task"]: r["n"] for r in con.execute(
                "SELECT task, COUNT(*) n FROM turns GROUP BY task")}
            by_day = {r["d"]: r["n"] for r in con.execute(
                "SELECT date(ts,'unixepoch','localtime') d, COUNT(*) n FROM turns GROUP BY d ORDER BY d DESC LIMIT 14")}
            good = con.execute("SELECT COUNT(*) FROM turns WHERE quality >= ?", (MIN_QUALITY,)).fetchone()[0]
            sig = con.execute(
                "SELECT COUNT(*) FROM turns WHERE signals LIKE '%\"corrected\":true%' OR signals LIKE '%\"reask\":true%'"
            ).fetchone()[0]
            unexported = con.execute("SELECT COUNT(*) FROM turns WHERE export_batch='' AND status='closed'").fetchone()[0]
        return {
            "ok": True, "db": str(db_path or DB_PATH), "schema": SCHEMA,
            "total": total, "by_status": by_status, "by_lang": by_lang,
            "by_task": by_task, "by_day": by_day,
            "quality_ok": good, "quality_ratio": round(good / total, 3) if total else 0.0,
            "bad_signal": sig, "chua_export": unexported,
            "min_quality": MIN_QUALITY, "store_text": STORE_TEXT,
        }
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
