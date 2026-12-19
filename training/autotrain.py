#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""autotrain.py — Vòng tự động train cho CRAZYTOP Tier 1.

Ý tưởng: VPS (Oracle Free) KHÔNG có GPU nên không train được LoRA. Chia việc:

    VPS  (chạy 24/7)                    MÁY GPU (chạy 1-2 giờ/lần)
    thu thập hội thoại                  nhận job → chạy LoRA → xuất GGUF
    lọc chất lượng, dedupe              (Kaggle free / Colab / thuê 4090)
    tách train/val, xuất JOB     →      |
    chấm điểm (eval)             ←      |
    promote / rollback

Lệnh:
  python3 training/autotrain.py selftest
  python3 training/autotrain.py collect --db data/bot.sqlite3
  python3 training/autotrain.py build
  python3 training/autotrain.py eval --model qwen2.5:3b
  python3 training/autotrain.py job
  python3 training/autotrain.py train --job training/jobs/<ts>     # chỉ trên máy GPU
  python3 training/autotrain.py promote --gguf out/gguf/model.gguf # --yes mới thật sự đổi
  python3 training/autotrain.py loop --notify                      # cron 3h sáng
  python3 training/autotrain.py status

Nguyên tắc an toàn (không được vi phạm khi sửa file này):
  · KHÔNG bao giờ xoá/ghi vào data/ (điểm và hội thoại của người dùng).
  · Không train khi < --min-samples mẫu (mặc định 300): học thuộc, tệ hơn.
  · Mọi thay đổi model phải qua eval; eval tụt quá ngưỡng thì tự rollback .env.
  · Không ghi token ra stdout/log.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import random
import re
import shutil
import sqlite3
import statistics
import subprocess
import sys
import time
import unicodedata
import urllib.error
import urllib.request
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Sequence

try:  # Python 3.9+
    from zoneinfo import ZoneInfo
except Exception:  # pragma: no cover
    ZoneInfo = None  # type: ignore

# ------------------------------------------------------------------ đường dẫn

ROOT = Path(os.getenv("AUTOTRAIN_ROOT", str(Path(__file__).resolve().parent.parent))).resolve()
TRAINING = ROOT / "training"
STATE_DIR = Path(os.getenv("AUTOTRAIN_STATE", str(TRAINING / "state")))
DATASET_DIR = Path(os.getenv("AUTOTRAIN_DATASET", str(TRAINING / "dataset")))
JOBS_DIR = Path(os.getenv("AUTOTRAIN_JOBS", str(TRAINING / "jobs")))
INBOX_DIR = Path(os.getenv("AUTOTRAIN_INBOX", str(TRAINING / "inbox")))
GOLDEN_FILE = Path(os.getenv("AUTOTRAIN_GOLDEN", str(TRAINING / "golden_set.jsonl")))
RAW_PAIRS = DATASET_DIR / "raw_pairs.jsonl"
TRAIN_FILE = DATASET_DIR / "train.jsonl"
VAL_FILE = DATASET_DIR / "val.jsonl"
REPORT_FILE = DATASET_DIR / "report.json"
STATE_FILE = STATE_DIR / "state.json"
# Dòng rỗng trong .env = chưa đặt → dùng mặc định (tránh Path("") = ".")
DB_DEFAULT = Path(os.getenv("AUTOTRAIN_DB") or str(ROOT / "data" / "bot.sqlite3"))
ENV_FILE = Path(os.getenv("AUTOTRAIN_ENV") or str(ROOT / ".env"))
CORE_FILE = ROOT / "core" / "system_prompt.txt"

TZ = ZoneInfo("Asia/Ho_Chi_Minh") if ZoneInfo else timezone.utc
LANGS = ("vi", "en", "zh")
LANG_NAME = {
    "vi": "Vietnamese (tiếng Việt)",
    "en": "English",
    "zh": "Simplified Chinese (简体中文)",
}
LOCK_LINE = (
    "## KHOÁ NGÔN NGỮ LƯỢT NÀY\n"
    "IMPORTANT: Reply ONLY in {name}. "
    "Do not switch language even if the user writes in another language. "
    "Keep formatting and emojis."
)

# ------------------------------------------------------------------ tiện ích


def now() -> str:
    return datetime.now(TZ).isoformat(timespec="seconds")


def stamp() -> str:
    return datetime.now(TZ).strftime("%Y%m%d-%H%M%S")


def jprint(obj: Any) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=2, sort_keys=True))


def read_json(path: Path, default: Any = None) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def write_json(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(path)


def write_jsonl(path: Path, rows: Iterable[dict]) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    n = 0
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
            n += 1
    tmp.replace(path)
    return n


def read_jsonl(path: Path) -> list[dict]:
    rows: list[dict] = []
    if not path.exists():
        return rows
    with path.open("r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(obj, dict):
                rows.append(obj)
    return rows


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def norm_ws(text: str) -> str:
    text = (text or "").replace("\r\n", "\n").replace("\r", "\n").replace("\u00a0", " ")
    text = re.sub(r"[ \t]+", " ", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def unaccent(text: str) -> str:
    text = unicodedata.normalize("NFD", (text or "").replace("đ", "d").replace("Đ", "D"))
    return "".join(ch for ch in text if unicodedata.category(ch) != "Mn")


RE_WORD = re.compile(r"[0-9a-zà-ỹđ]+", re.IGNORECASE)
VI_CHARS = re.compile(
    "[àáảãạăâằắẳẵặầấẩẫậèéẻẽẹêềếểễệìíỉĩịòóỏõọôồốổỗộơờớởỡợùúủũụưừứửữựỳýỷỹỵđ]",
    re.IGNORECASE,
)
CJK_CHARS = re.compile(r"[\u4e00-\u9fff]")
EN_STOP = set(
    "the a an and or but of to in on at for with from by as is are was were be been "
    "being it its this that these those he she they we you i not no do does did have "
    "has had will would can could should may might than then there here about into "
    "over under more most very just also only some any all one two three".split()
)
VI_STOP = set(
    "và của là có không được cho với thì mà này kia những các một hai ba rồi đã đang sẽ "
    "trong ngoài trên dưới ra vào lên xuống nhưng vì nên nếu khi sau trước đây đó "
    "rất quá lắm cũng vẫn còn phải bị để về tới từ theo tại do nó họ mình bạn "
    "chúng ta tôi anh em ông bà người cái con việc điều chuyện thứ lần".split()
)


def words(text: str) -> list[str]:
    return [w.lower() for w in RE_WORD.findall(unicodedata.normalize("NFC", text or ""))]


def detect_lang(text: str) -> str:
    """vi / en / zh / "" — dùng cho cả lọc dataset và chấm điểm."""
    text = text or ""
    letters = [ch for ch in text if ch.isalpha()]
    if len(letters) < 6:
        return ""
    if len(CJK_CHARS.findall(text)) / len(letters) > 0.25:
        return "zh"
    if len(VI_CHARS.findall(text)) / len(letters) > 0.05:
        return "vi"
    toks = words(text)
    if len(toks) < 3:
        return ""
    vi_hits = sum(1 for w in toks if w in VI_STOP)
    en_hits = sum(1 for w in toks if w in EN_STOP)
    if vi_hits > en_hits:
        return "vi"
    if en_hits >= 2:
        return "en"
    return "vi" if vi_hits else ""


# ------------------------------------------------------------------ nhận dạng việc

TASK_RULES: list[tuple[str, re.Pattern[str]]] = [
    ("title_hook", re.compile(
        r"(\bhook\b|tiêu đề|title|thumbnail|thumb|3 hook|5 hook|mở bài|giật tít)", re.IGNORECASE)),
    ("football_stats", re.compile(
        r"(thống kê|stat|chỉ số|số liệu|tỉ số|bàn thắng|kiến tạo|xg|chuyền bóng|"
        r"đội hình|chuyển nhượng|lịch thi đấu|bảng xếp hạng)", re.IGNORECASE)),
    ("caption_social", re.compile(
        r"(caption|chú thích|mô tả bài|hashtag|đăng bài|\bpost\b|facebook|instagram|"
        r"threads|tiktok caption)", re.IGNORECASE)),
    ("video_script", re.compile(
        r"(kịch bản|script|video|clip|reels|shorts|60 giây|60s|30 giây|dựng video)", re.IGNORECASE)),
    ("translate", re.compile(
        r"(\bdịch\b|translate|sang tiếng|sang english|dịch sang)", re.IGNORECASE)),
    ("pipeline_code", re.compile(
        r"(ffmpeg|lệnh|regex|công thức|đoạn code|viết code|python|prompt cho)", re.IGNORECASE)),
    ("research_brief", re.compile(
        r"(tóm tắt|brief|nghiên cứu|đọc link|bóc tách|summary|research|phân tích bài)", re.IGNORECASE)),
    ("qa_summary", re.compile(
        r"(giải thích|so sánh|vì sao|tại sao|là gì|như thế nào|hỏi đáp)", re.IGNORECASE)),
]


def infer_task(prompt: str) -> str:
    for name, rx in TASK_RULES:
        if rx.search(prompt or ""):
            return name
    return "other"


# ------------------------------------------------------------------ simhash / dedupe

def simhash(text: str, bits: int = 64) -> int:
    toks = words(text)
    if not toks:
        return 0
    if len(toks) > 400:
        step = max(1, len(toks) // 400)
        toks = toks[::step]
    vec = [0] * bits
    for i in range(0, max(1, len(toks) - 2)):
        gram = " ".join(toks[i : i + 3])
        h = int(hashlib.blake2b(gram.encode("utf-8"), digest_size=8).hexdigest(), 16)
        for b in range(bits):
            vec[b] += 1 if (h >> b) & 1 else -1
    out = 0
    for b in range(bits):
        if vec[b] > 0:
            out |= 1 << b
    return out


def hamming(a: int, b: int) -> int:
    return bin(a ^ b).count("1")


class NearDedupe:
    """Lọc trùng gần: simhash 64-bit + 4 band (nhanh, đủ cho vài chục nghìn mẫu)."""

    def __init__(self, threshold: int = 3) -> None:
        self.threshold = threshold
        self.bands: dict[tuple[int, int], list[int]] = defaultdict(list)
        self.hashes: list[int] = []

    @staticmethod
    def _bands(h: int) -> list[tuple[int, int]]:
        return [(i, (h >> (16 * i)) & 0xFFFF) for i in range(4)]

    def is_dup(self, h: int) -> bool:
        for key in self._bands(h):
            for other in self.bands.get(key, ()):
                if hamming(h, other) <= self.threshold:
                    return True
        return False

    def add(self, h: int) -> None:
        self.hashes.append(h)
        for key in self._bands(h):
            self.bands[key].append(h)


def repetition_ratio(text: str, n: int = 4) -> float:
    toks = words(text)
    if len(toks) < n * 3:
        return 0.0
    grams = [tuple(toks[i : i + n]) for i in range(len(toks) - n + 1)]
    return 1.0 - (len(set(grams)) / len(grams))


# ------------------------------------------------------------------ cổng chất lượng

BANNED_OPENINGS = (
    "chắc chắn rồi", "câu hỏi hay", "tất nhiên rồi", "dưới đây là", "đây là kết quả",
    "certainly", "of course", "great question", "here is the", "here's the", "sure,",
)
PLACEHOLDER = re.compile(
    r"(<DÁN NGUYÊN VĂN|TODO|FIXME|lorem ipsum|\[CẦN ĐIỀN\]|\[điền\]|xxx|\.\.\.\s*$)",
    re.IGNORECASE,
)
CORRECTION = re.compile(
    r"(sai rồi|sai bét|sai r|không đúng|ko đúng|k đúng|chưa đúng|không phải|"
    r"sửa lại|làm lại|trả lời lại|dở quá|tệ quá|vô dụng|ngu|nhảm|"
    r"\bwrong\b|\bincorrect\b|not right|try again|redo|bad answer)",
    re.IGNORECASE,
)


@dataclass
class Gate:
    min_user: int = 8
    min_reply: int = 60
    max_reply: int = 9000
    max_repeat: float = 0.30

    def check(self, user: str, reply: str, lang: str) -> list[str]:
        reasons: list[str] = []
        u, r = norm_ws(user), norm_ws(reply)
        if len(u) < self.min_user:
            reasons.append("user_too_short")
        if len(r) < self.min_reply:
            reasons.append("reply_too_short")
        if len(r) > self.max_reply:
            reasons.append("reply_too_long")
        if u and unaccent(u.lower()) in unaccent(r.lower()):
            reasons.append("echo_prompt")
        if PLACEHOLDER.search(r):
            reasons.append("placeholder")
        head = unaccent(r[:60].lower())
        if any(head.startswith(unaccent(o)) for o in BANNED_OPENINGS):
            reasons.append("banned_opening")
        if repetition_ratio(r) > self.max_repeat:
            reasons.append("repetitive")
        if lang and detect_lang(r) not in ("", lang):
            reasons.append("lang_mismatch")
        return reasons


def looks_like_correction(text: str) -> bool:
    t = norm_ws(text)
    return bool(t) and len(t) < 200 and bool(CORRECTION.search(t))


# ------------------------------------------------------------------ system prompt

def load_core() -> str:
    if not CORE_FILE.exists():
        raise SystemExit(f"Không thấy {CORE_FILE} — chạy từ thư mục project CRAZYTOP.")
    raw = CORE_FILE.read_text(encoding="utf-8")
    m = re.search(r"^\[BEGIN PROMPT\]\s*$", raw, re.M)
    n = re.search(r"^\[END PROMPT\]\s*$", raw, re.M)
    if m and n and n.start() > m.start():
        return raw[m.end() : n.start()].strip()
    return raw.strip()


def system_for(lang: str, core: str, lock: bool = True) -> str:
    lang = lang if lang in LANG_NAME else "vi"
    text = core.replace("{LANG_NAME}", LANG_NAME[lang])
    if lock:
        text += "\n\n" + LOCK_LINE.format(name=LANG_NAME[lang])
    return text


# ------------------------------------------------------------------ state

def prune_state(keep: int = 30) -> None:
    """Giữ N file eval-*/loop-* mới nhất, xoá phần cũ để disk không phình."""
    for pattern in ("eval-2*.json", "loop-2*.json"):
        files = sorted(STATE_DIR.glob(pattern))
        for old in files[:-keep] if len(files) > keep else []:
            try:
                old.unlink()
            except OSError:
                pass


def load_state() -> dict:
    st = read_json(STATE_FILE, {}) or {}
    st.setdefault("created", now())
    st.setdefault("baseline_score", None)
    st.setdefault("last_eval", None)
    st.setdefault("outstanding_job", None)
    st.setdefault("promoted", None)
    st.setdefault("last_job_samples", 0)
    st.setdefault("history", [])
    return st


def save_state(st: dict) -> None:
    st["history"] = st.get("history", [])[-40:]
    prune_state()
    st["updated"] = now()
    write_json(STATE_FILE, st)


# ------------------------------------------------------------------ COLLECT

def open_ro(db: Path) -> sqlite3.Connection:
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=10)
    con.row_factory = sqlite3.Row
    return con


def collect_pairs(db: Path, gate: Gate, limit: int = 0) -> tuple[list[dict], Counter]:
    """Đọc messages (scope='chat') → cặp (user, assistant) đã qua cổng chất lượng.

    Tín hiệu phủ định dùng được offline: nếu ngay sau câu trả lời, user nhắn kiểu
    "sai rồi / không đúng / làm lại" thì cặp đó bị loại.
    """
    stats: Counter = Counter()
    if not db.exists():
        stats["db_missing"] += 1
        return [], stats

    con = open_ro(db)
    try:
        rows = con.execute(
            "SELECT user_id, role, content FROM messages WHERE scope='chat' ORDER BY user_id, id"
        ).fetchall()
    except sqlite3.DatabaseError as exc:
        stats[f"db_error:{str(exc)[:40]}"] += 1
        return [], stats
    finally:
        con.close()

    per_user: dict[int, list[tuple[str, str]]] = defaultdict(list)
    for row in rows:
        uid = int(row["user_id"] or 0)
        content = row["content"] or ""
        per_user[uid].append((str(row["role"]), content))

    out: list[dict] = []
    dedupe = NearDedupe(3)
    for uid, msgs in per_user.items():
        for i in range(len(msgs) - 1):
            role, user = msgs[i]
            role2, reply = msgs[i + 1]
            if role != "user" or role2 != "assistant":
                continue
            stats["pairs_seen"] += 1
            lang = detect_lang(user) or "vi"
            if not lang:
                stats["no_lang"] += 1
                continue
            nxt = msgs[i + 2][1] if i + 2 < len(msgs) and msgs[i + 2][0] == "user" else ""
            if nxt and looks_like_correction(nxt):
                stats["dropped_correction"] += 1
                continue
            reasons = gate.check(user, reply, lang)
            if reasons:
                for r in reasons:
                    stats[f"drop:{r}"] += 1
                continue
            h = simhash(user + " " + reply)
            if dedupe.is_dup(h):
                stats["dropped_dup"] += 1
                continue
            dedupe.add(h)
            out.append(
                {
                    "src": "bot",
                    "lang": lang,
                    "task": infer_task(user),
                    "user": norm_ws(user),
                    "assistant": norm_ws(reply),
                    "uid": hashlib.sha1(str(uid).encode()).hexdigest()[:8],
                    "salt": h,
                }
            )
            stats["kept"] += 1
            if limit and len(out) >= limit:
                return out, stats
    return out, stats


def cmd_collect(args: argparse.Namespace) -> int:
    db = Path(args.db)
    gate = Gate(min_user=args.min_user, min_reply=args.min_reply, max_reply=args.max_reply)
    rows, stats = collect_pairs(db, gate, limit=args.limit)
    # gộp với lần trước (giữ mẫu cũ), vẫn dedupe toàn bộ
    old = read_jsonl(RAW_PAIRS)
    merged = rows + old
    dedupe = NearDedupe(3)
    final: list[dict] = []
    for row in merged:
        h = simhash(row.get("user", "") + " " + row.get("assistant", ""))
        if dedupe.is_dup(h):
            stats["merged_dup"] += 1
            continue
        dedupe.add(h)
        final.append(row)
    n = write_jsonl(RAW_PAIRS, final)
    st = load_state()
    st["last_collect"] = {"at": now(), "db": str(db), "new": len(rows), "total": n}
    st["history"].append({"cmd": "collect", "at": now(), "new": len(rows), "total": n})
    save_state(st)
    if getattr(args, "quiet", False):
        return 0
    if args.json:
        jprint({"ok": True, "db": str(db), "new": len(rows), "total": n, "stats": dict(stats)})
    else:
        print(f"COLLECT ok · mới {len(rows)} · tổng {n} · loại {sum(v for k, v in stats.items() if k.startswith('drop'))}")
        for k, v in sorted(stats.items()):
            if k.startswith("drop") or k in ("pairs_seen", "kept", "db_missing"):
                print(f"  {k:22s} {v}")
    return 0


# ------------------------------------------------------------------ BUILD

def load_inbox() -> list[dict]:
    """Mẫu tự thêm trong training/inbox/ (jsonl dạng {user, assistant[, lang, task]})."""
    rows: list[dict] = []
    if not INBOX_DIR.exists():
        return rows
    for path in sorted(INBOX_DIR.glob("*.jsonl")):
        for row in read_jsonl(path):
            if "user" in row and "assistant" in row:
                row.setdefault("src", f"inbox:{path.name}")
                rows.append(row)
            elif "messages" in row:
                msgs = row["messages"]
                users = [m for m in msgs if m.get("role") == "user"]
                bots = [m for m in msgs if m.get("role") == "assistant"]
                if users and bots:
                    rows.append(
                        {
                            "src": f"inbox:{path.name}",
                            "user": users[-1].get("content", ""),
                            "assistant": bots[-1].get("content", ""),
                        }
                    )
    return rows


def load_existing_sft() -> list[dict]:
    """SFT do gen_sft.py sinh ra (nếu có) — dùng lại, không sinh lại."""
    rows: list[dict] = []
    for name in ("sft.jsonl", "sample.jsonl"):
        path = TRAINING / name
        if not path.exists():
            continue
        for row in read_jsonl(path):
            msgs = row.get("messages") or []
            users = [m for m in msgs if m.get("role") == "user"]
            bots = [m for m in msgs if m.get("role") == "assistant" and (m.get("content") or "").strip()]
            if not users or not bots:
                continue
            content = bots[-1].get("content", "")
            if PLACEHOLDER.search(content):  # sample.jsonl có template rỗng
                continue
            rows.append(
                {
                    "src": name,
                    "user": users[-1].get("content", ""),
                    "assistant": content,
                }
            )
    return rows


def balance(
    items: list[dict],
    targets: dict[str, float],
    seed: int = 42,
    strict: bool = False,
    max_share: float = 0.8,
) -> tuple[list[dict], dict]:
    """Cân tỉ lệ ngôn ngữ. Hai chế độ, chọn theo mục đích:

    · Mặc định (giữ dữ liệu): chỉ cắt khi MỘT ngôn ngữ chiếm quá `max_share`
      (0.8). Tránh "monoculture" mà không vứt mẫu quý.
    · `strict=True`: ép đúng tỉ lệ mục tiêu (vi .6 / en .4). Dataset sẽ nhỏ đi,
      bằng mức mà ngôn ngữ hiếm nhất cho phép — thà ít mà đúng tỉ lệ.
    Không bao giờ bịa thêm mẫu.
    """
    rng = random.Random(seed)
    groups: dict[str, list[dict]] = defaultdict(list)
    for it in items:
        groups[it["lang"]].append(it)
    for g in groups.values():
        rng.shuffle(g)

    total = len(items)
    if total == 0 or len(groups) < 2:
        return list(items), dict(Counter(it["lang"] for it in items))

    if strict:
        # trần tổng khả thi = mức ngôn ngữ hiếm nhất chịu được
        feasible = min(len(pool) / targets[lang] for lang, pool in groups.items() if lang in targets and targets[lang] > 0)
        caps = {lang: int(math.floor(feasible * targets[lang])) for lang in targets}
    else:
        # trần của 1 ngôn ngữ tính theo phần còn lại, để TỈ LỆ SAU KHI CẮT đúng bằng max_share
        ratio = max_share / max(1e-9, (1.0 - max_share))
        caps = {
            lang: max(1, int(math.floor((total - len(pool)) * ratio)))
            for lang, pool in groups.items()
        }

    picked = {lang: pool[: caps.get(lang, len(pool))] for lang, pool in groups.items()}

    # còn chỗ trống (khi strict và một nhóm thiếu mẫu) → lấp theo tỉ lệ, không vượt trần
    budget = total - sum(len(v) for v in picked.values()) if not strict else 0
    order = sorted(caps, key=lambda l: -targets.get(l, 0))
    while budget > 0:
        moved = False
        for lang in order:
            if budget <= 0:
                break
            pool = groups.get(lang, [])
            if len(picked.get(lang, [])) >= min(caps.get(lang, len(pool)), len(pool)):
                continue
            picked.setdefault(lang, []).append(pool[len(picked[lang])])
            budget -= 1
            moved = True
        if not moved:
            break

    out = [row for lang in sorted(picked) for row in picked[lang]]
    rng.shuffle(out)
    dist = {lang: len(v) for lang, v in sorted(picked.items()) if v}
    return out, dist


def to_record(item: dict, core: str) -> dict:
    lang = item.get("lang") or detect_lang(item["user"]) or "vi"
    return {
        "messages": [
            {"role": "system", "content": system_for(lang, core)},
            {"role": "user", "content": item["user"]},
            {"role": "assistant", "content": item["assistant"]},
        ],
        "lang": lang,
        "task": item.get("task") or infer_task(item["user"]),
        "src": item.get("src", "bot"),
    }


def cmd_build(args: argparse.Namespace) -> int:
    gate = Gate(min_user=args.min_user, min_reply=args.min_reply, max_reply=args.max_reply)
    core = load_core()
    raw = read_jsonl(RAW_PAIRS) + load_inbox() + load_existing_sft()
    if not raw:
        if not getattr(args, "quiet", False):
            print("BUILD dừng: chưa có mẫu nào. Chạy `collect` trước (hoặc bỏ .jsonl vào training/inbox/).")
        return 2

    stats: Counter = Counter()
    dedupe = NearDedupe(3)
    clean: list[dict] = []
    for row in raw:
        user = norm_ws(str(row.get("user", "")))
        reply = norm_ws(str(row.get("assistant", "")))
        lang = row.get("lang") or detect_lang(user) or ""
        if lang not in LANGS:
            lang = detect_lang(user) or "vi"
        stats[f"src:{row.get('src', '?')}"] += 1
        if not user or not reply:
            stats["drop:empty"] += 1
            continue
        reasons = gate.check(user, reply, lang)
        if reasons:
            for r in reasons:
                stats[f"drop:{r}"] += 1
            continue
        h = simhash(user)
        if dedupe.is_dup(h):
            stats["drop:dup_prompt"] += 1
            continue
        dedupe.add(h)
        clean.append(
            {
                "lang": lang,
                "task": row.get("task") or infer_task(user),
                "user": user,
                "assistant": reply,
                "src": row.get("src", "?"),
            }
        )
        stats["kept"] += 1

    quiet = bool(getattr(args, "quiet", False))
    if not clean:
        if not quiet:
            print("BUILD dừng: toàn bộ mẫu bị cổng chất lượng loại. Bảng lý do bên dưới.")
        for k, v in sorted(stats.items()):
            if k.startswith("drop") and not quiet:
                print(f"  {k:22s} {v}")
        return 3

    targets = parse_targets(args.balance) if args.no_balance is False else {}
    dist: dict[str, int] = {}
    if targets:
        clean, dist = balance(
            clean,
            targets,
            seed=args.seed,
            strict=bool(getattr(args, "balance_strict", False)),
            max_share=float(getattr(args, "max_share", 0.8)),
        )
    else:
        dist = dict(Counter(it["lang"] for it in clean))

    rng = random.Random(args.seed)
    rng.shuffle(clean)
    n_val = max(1, int(round(len(clean) * args.val_split))) if len(clean) >= 40 else 1
    val = clean[:n_val]
    train = clean[n_val:]

    n_train = write_jsonl(TRAIN_FILE, (to_record(it, core) for it in train))
    n_val_out = write_jsonl(VAL_FILE, (to_record(it, core) for it in val))

    by_task = Counter(it["task"] for it in train)
    lens = [len(it["assistant"]) for it in train] or [0]
    report = {
        "at": now(),
        "samples_in": len(raw),
        "train": n_train,
        "val": n_val_out,
        "lang": dist,
        "task": dict(by_task),
        "rejects": {k: v for k, v in sorted(stats.items()) if k.startswith("drop")},
        "sources": {k: v for k, v in sorted(stats.items()) if k.startswith("src:")},
        "reply_chars": {
            "min": min(lens),
            "median": int(statistics.median(lens)),
            "max": max(lens),
        },
        "files": {"train": str(TRAIN_FILE), "val": str(VAL_FILE)},
        "ready_to_train": n_train >= args.min_samples,
        "min_samples": args.min_samples,
    }
    write_json(REPORT_FILE, report)

    st = load_state()
    st["last_build"] = {"at": now(), "train": n_train, "val": n_val_out, "lang": dist}
    st["history"].append({"cmd": "build", "at": now(), "train": n_train, "val": n_val_out})
    save_state(st)

    if quiet:
        return 0
    if args.json:
        jprint(report)
    else:
        print(f"BUILD ok · train {n_train} · val {n_val_out} · ngôn ngữ {dist}")
        print(f"  task: {dict(by_task)}")
        if report["rejects"]:
            print(f"  loại: {report['rejects']}")
        print(f"  sẵn sàng train: {'CÓ' if report['ready_to_train'] else 'CHƯA'} (cần {args.min_samples}+ mẫu train)")
    return 0


def parse_targets(spec: str) -> dict[str, float]:
    out: dict[str, float] = {}
    for part in spec.split(","):
        if "=" not in part:
            continue
        k, v = part.split("=", 1)
        k = k.strip()
        if k in LANGS:
            try:
                out[k] = float(v)
            except ValueError:
                continue
    return out or {"vi": 0.6, "en": 0.4}


# ------------------------------------------------------------------ EVAL

NUMBER = re.compile(r"\d")


def unaccent_lower(text: str) -> str:
    return unaccent((text or "").lower())


def check_needs(answer: str, needs: Sequence[str]) -> dict[str, bool]:
    hay = unaccent_lower(answer)
    out: dict[str, bool] = {}
    for need in needs:
        token = need.strip()
        if token.startswith("re:"):
            try:
                out[token] = bool(re.search(token[3:], answer or "", re.IGNORECASE | re.MULTILINE))
            except re.error:
                out[token] = False
        else:
            out[token] = unaccent_lower(token) in hay
    return out


def score_item(item: dict, answer: str) -> dict:
    answer = answer or ""
    checks: dict[str, bool] = {}
    checks.update(check_needs(answer, item.get("needs", [])))
    lang = item.get("lang", "vi")
    got_lang = detect_lang(answer)
    checks["lang"] = got_lang in ("", lang)
    wc = len(answer.split())
    if item.get("min_words"):
        checks["min_words"] = wc >= int(item["min_words"])
    if item.get("max_words"):
        checks["max_words"] = wc <= int(item["max_words"])
    if item.get("needs_numbers"):
        checks["numbers"] = bool(NUMBER.search(answer))
    if item.get("forbid_openings"):
        head = unaccent_lower(answer.strip()[:60])
        checks["no_banned_opening"] = not any(head.startswith(unaccent(o)) for o in BANNED_OPENINGS)
    if item.get("max_hashtags"):
        checks["hashtags"] = len(re.findall(r"#\w+", answer)) <= int(item["max_hashtags"])
    if not answer.strip():
        checks["non_empty"] = False
    else:
        checks["non_empty"] = True
    total = len(checks) or 1
    passed = sum(1 for v in checks.values() if v)
    return {
        "id": item.get("id", "?"),
        "score": round(100.0 * passed / total, 1),
        "checks": checks,
        "failed": [k for k, v in checks.items() if not v],
        "words": wc,
    }


STUB_FILL = {
    "vi": "Phần này viết bằng tiếng Việt có dấu, nêu số liệu cụ thể và hướng dẫn rõ ràng cho người xem.",
    "en": "This section is written in English with concrete numbers and clear direction for the viewer.",
    "zh": "本节用简体中文书写，包含具体数字与清晰的观看指引。",
}


def stub_answer(item: dict, quality: str = "good") -> str:
    """Sinh câu trả lời giả ĐÚNG cấu trúc cho từng bộ đề (chỉ dùng để test máy chấm điểm)."""
    if quality == "bad":
        return "ok"
    lang = item.get("lang", "vi")
    fill = STUB_FILL.get(lang, STUB_FILL["vi"])
    needs = list(item.get("needs", []))
    numbered = [n for n in needs if re.fullmatch(r"\d\)", n)]
    plain = [n for n in needs if not n.startswith("re:") and not re.fullmatch(r"\d\)", n)]

    parts: list[str] = []
    if numbered:
        for n in numbered[:3]:
            parts.append(f"{n} 90 phút, 2 bàn và 68% tranh chấp — {fill}")
        if plain:
            parts.append("CHỐT: chọn ý 1 vì có số liệu rõ ràng — " + fill)
    else:
        for n in plain:
            parts.append(f"**{n}:** {fill}")

    # need dạng regex: rút literal trong pattern ra để câu trả lời giả có chứa
    for n in needs:
        if not n.startswith("re:"):
            continue
        pattern = n[3:]
        if pattern.startswith("^[-"):
            parts.insert(0, "- Ý chính một: số liệu 62%\n- Ý chính hai: 15 lần sút")
            continue
        literals = [w for w in re.findall(r"[A-Za-z0-9_.\-]{2,}", pattern) if w.lower() != "re"]
        if literals:
            parts.append("Lệnh mẫu: " + " ".join(literals[:4]) + " in.mp4 out.mp4")

    base = "\n\n".join(parts) if parts else fill * 3
    if item.get("needs_numbers"):
        base += "\n- 90 phút · 2 bàn · 62% kiểm soát bóng"
    min_w = int(item.get("min_words") or 0)
    guard = 0
    while len(base.split()) < min_w and guard < 60:
        base += "\n" + fill
        guard += 1
    max_w = int(item.get("max_words") or 0)
    if max_w and len(base.split()) > max_w:
        base = " ".join(base.split()[:max_w])
    return base


def call_api(base_url: str, token: str, model: str | None, item: dict, timeout: float) -> str:
    body = {
        "message": item["prompt"],
        "lang": item.get("lang", "vi"),
        "user_id": 0,
        "use_memory": False,
        "save_memory": False,
    }
    if model:
        body["model"] = model
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        base_url.rstrip("/") + "/chat",
        data=data,
        headers={
            "Content-Type": "application/json",
            **({"Authorization": f"Bearer {token}"} if token else {}),
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as exc:
        return f"__ERROR__ HTTP {exc.code}"
    except Exception as exc:  # noqa: BLE001
        return f"__ERROR__ {type(exc).__name__}"
    return str(payload.get("answer", ""))


def run_eval(
    items: list[dict],
    driver: str,
    model: str | None,
    api: str,
    token: str,
    timeout: float,
    stub_quality: str,
) -> dict:
    results: list[dict] = []
    for item in items:
        if driver == "stub":
            answer = stub_answer(item, stub_quality)
        else:
            answer = call_api(api, token, model, item, timeout)
        if answer.startswith("__ERROR__"):
            results.append(
                {"id": item.get("id", "?"), "score": 0.0, "checks": {}, "failed": [answer], "words": 0}
            )
        else:
            results.append(score_item(item, answer))
    total = sum(r["score"] for r in results) / max(1, len(results))
    by_task: dict[str, list[float]] = defaultdict(list)
    by_lang: dict[str, list[float]] = defaultdict(list)
    for item, res in zip(items, results):
        by_task[item.get("task", "other")].append(res["score"])
        by_lang[item.get("lang", "vi")].append(res["score"])
    return {
        "at": now(),
        "driver": driver,
        "model": model,
        "stub_quality": stub_quality if driver == "stub" else None,
        "n": len(results),
        "score": round(total, 1),
        "by_task": {k: round(sum(v) / len(v), 1) for k, v in sorted(by_task.items())},
        "by_lang": {k: round(sum(v) / len(v), 1) for k, v in sorted(by_lang.items())},
        "items": results,
    }


def load_golden() -> list[dict]:
    rows = read_jsonl(GOLDEN_FILE)
    if not rows:
        raise SystemExit(f"Không thấy bộ đề {GOLDEN_FILE}")
    return rows


def cmd_eval(args: argparse.Namespace) -> int:
    items = load_golden()
    if args.only:
        keep = set(args.only.split(","))
        items = [it for it in items if it.get("task") in keep or it.get("id") in keep]
    if args.limit:
        items = items[: args.limit]
    res = run_eval(
        items,
        driver=args.driver,
        model=args.model,
        api=args.api,
        token=args.token or os.getenv("CRAZYTOP_TOKEN", ""),
        timeout=args.timeout,
        stub_quality=args.stub_quality,
    )
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    out = STATE_DIR / f"eval-{stamp()}.json"
    write_json(out, res)
    write_json(STATE_DIR / "eval-latest.json", res)

    st = load_state()
    st["last_eval"] = {k: res[k] for k in ("at", "driver", "model", "score", "n", "by_task")}
    if args.set_baseline or st.get("baseline_score") is None:
        st["baseline_score"] = res["score"]
        st["baseline"] = {"at": now(), "model": args.model, "score": res["score"]}
    st["history"].append({"cmd": "eval", "at": now(), "score": res["score"], "model": args.model})
    save_state(st)

    baseline = st.get("baseline_score")
    delta = None if baseline is None else round(res["score"] - baseline, 1)
    if args.json:
        jprint({**{k: v for k, v in res.items() if k != "items"}, "baseline": baseline, "delta": delta, "file": str(out)})
    else:
        print(f"EVAL {res['score']}/100 · {res['n']} mục · driver={args.driver} model={args.model or '-'}")
        print(f"  theo việc: {res['by_task']}")
        print(f"  theo ngôn ngữ: {res['by_lang']}")
        if delta is not None:
            sign = "+" if delta >= 0 else ""
            print(f"  so baseline {baseline}: {sign}{delta}")
        print(f"  chi tiết: {out}")
    if args.strict and delta is not None and delta < -(args.threshold):
        print(f"THẤT BẠI: tụt {abs(delta)} điểm > ngưỡng {args.threshold}")
        return 4
    return 0


# ------------------------------------------------------------------ JOB (cho máy GPU)

GPU_TRAIN_TEMPLATE = r'''#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Job train CRAZYTOP — chạy trên MÁY CÓ GPU (Kaggle / Colab / thuê 4090).

Cài:  pip install "unsloth[cu121] @ git+https://github.com/unslothai/unsloth" trl peft datasets
Chạy: python train_gpu.py --data train.jsonl --val val.jsonl --out out
"""
import argparse, json, os
from pathlib import Path

import torch
from datasets import load_dataset
from trl import SFTConfig, SFTTrainer
from unsloth import FastLanguageModel


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="__BASE__")
    ap.add_argument("--data", default="train.jsonl")
    ap.add_argument("--val", default="val.jsonl")
    ap.add_argument("--out", default="out")
    ap.add_argument("--epochs", type=float, default=__EPOCHS__)
    ap.add_argument("--lr", type=float, default=__LR__)
    ap.add_argument("--bs", type=int, default=__BS__)
    ap.add_argument("--grad-accum", type=int, default=__GRAD__)
    ap.add_argument("--max-len", type=int, default=__MAX_LEN__)
    ap.add_argument("--rank", type=int, default=__RANK__)
    args = ap.parse_args()

    if not torch.cuda.is_available():
        raise SystemExit("Không thấy GPU. Job này phải chạy trên máy có CUDA (Kaggle/Colab/4090).")

    model, tok = FastLanguageModel.from_pretrained(
        model_name=args.base, max_seq_length=args.max_len, dtype=None, load_in_4bit=True
    )
    model = FastLanguageModel.get_peft_model(
        model, r=args.rank, lora_alpha=args.rank * 2, lora_dropout=0.05,
        target_modules=["q_proj","k_proj","v_proj","o_proj","gate_proj","up_proj","down_proj"],
        use_gradient_checkpointing="unsloth",
    )

    ds = load_dataset("json", data_files={"train": args.data, "val": args.val})
    def to_text(rec):
        return {"text": tok.apply_chat_template(rec["messages"], tokenize=False)}
    ds = {k: v.map(to_text, remove_columns=v.column_names) for k, v in ds.items()}

    out = Path(args.out); out.mkdir(parents=True, exist_ok=True)
    trainer = SFTTrainer(
        model=model, tokenizer=tok,
        train_dataset=ds["train"], eval_dataset=ds["val"],
        args=SFTConfig(
            output_dir=str(out), num_train_epochs=args.epochs,
            per_device_train_batch_size=args.bs, gradient_accumulation_steps=args.grad,
            learning_rate=args.lr, lr_scheduler_type="cosine", warmup_ratio=0.03,
            logging_steps=10, save_strategy="epoch", eval_strategy="epoch",
            bf16=True, max_seq_length=args.max_len, dataset_text_field="text", packing=True,
        ),
    )
    trainer.train()
    model.save_pretrained(str(out / "lora")); tok.save_pretrained(str(out / "lora"))
    gguf = out / "gguf"
    model.save_pretrained_gguf(str(gguf), tok, quantization_method="q4_k_m")
    produced = sorted(str(p) for p in gguf.glob("*"))
    (out / "RESULT.json").write_text(json.dumps({
        "base": args.base, "gguf": produced, "steps": trainer.state.global_step,
        "epochs": args.epochs, "rank": args.rank,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    print("XONG. Nén thư mục out/ gửi lại VPS:", produced)


if __name__ == "__main__":
    main()
'''

MODELFILE = """FROM ./{gguf_name}
# Template lấy từ model gốc (Ollama tự thừa hưởng nếu không ghi). Chỉ cần FROM.
PARAMETER temperature 0.3
PARAMETER num_ctx 4096
"""


def cmd_job(args: argparse.Namespace) -> int:
    report = read_json(REPORT_FILE, {}) or {}
    train_rows = read_jsonl(TRAIN_FILE)
    if not train_rows:
        print("JOB dừng: chưa có train.jsonl. Chạy `build` trước.")
        return 2
    if len(train_rows) < args.min_samples and not args.force:
        print(
            f"JOB dừng: chỉ {len(train_rows)} mẫu (< {args.min_samples}). "
            "Dưới ngưỡng này train dễ hỏng giọng chung — thêm skill .md thay vì train. "
            "Dùng --force nếu vẫn muốn xuất job."
        )
        return 3

    job = JOBS_DIR / stamp()
    job.mkdir(parents=True, exist_ok=True)
    shutil.copy2(TRAIN_FILE, job / "train.jsonl")
    if VAL_FILE.exists():
        shutil.copy2(VAL_FILE, job / "val.jsonl")
    else:
        (job / "val.jsonl").write_text("", encoding="utf-8")

    gpu_src = GPU_TRAIN_TEMPLATE
    for token, value in {
        "__BASE__": args.base,
        "__EPOCHS__": args.epochs,
        "__LR__": args.lr,
        "__BS__": args.bs,
        "__GRAD__": args.grad_accum,
        "__MAX_LEN__": args.max_len,
        "__RANK__": args.rank,
    }.items():
        gpu_src = gpu_src.replace(token, str(value))
    (job / "train_gpu.py").write_text(gpu_src, encoding="utf-8")
    (job / "Modelfile.lora").write_text(MODELFILE.format(gguf_name="model.gguf"), encoding="utf-8")
    (job / "README.txt").write_text(
        "JOB TRAIN CRAZYTOP\n"
        "==================\n"
        "1) Đưa thư mục này lên máy có GPU (Kaggle: upload train.jsonl+val.jsonl+train_gpu.py;\n"
        "   hoặc thuê 4090 ~0.4$/h, 1-2h là xong với ~3k mẫu).\n"
        "2) pip install unsloth trl peft datasets\n"
        "3) python train_gpu.py --data train.jsonl --val val.jsonl --out out\n"
        "4) Mang out/gguf/*.gguf + Modelfile.lora về VPS:\n"
        "   python3 training/autotrain.py promote --gguf out/gguf/model.gguf --model crazytop-lora:3b --yes\n"
        "5) Soát: python3 training/autotrain.py status\n"
        "\nLƯU Ý: đừng train khi < 300 mẫu; 2-3 epoch; giữ nguyên Ring 0 khi train (manifest.json có sha).\n",
        encoding="utf-8",
    )

    manifest = {
        "created": now(),
        "train_samples": len(train_rows),
        "val_samples": len(read_jsonl(VAL_FILE)),
        "base_model": args.base,
        "hyper": {
            "epochs": args.epochs,
            "lr": args.lr,
            "batch": args.bs,
            "grad_accum": args.grad_accum,
            "max_len": args.max_len,
            "rank": args.rank,
        },
        "files": {
            "train.jsonl": sha256_file(job / "train.jsonl"),
            "val.jsonl": sha256_file(job / "val.jsonl"),
            "train_gpu.py": sha256_file(job / "train_gpu.py"),
        },
        "ring0": {
            "sha256": hashlib.sha256(load_core().encode("utf-8")).hexdigest(),
            "note": "Đổi Ring 0 sau khi train = LoRA lệch template. Giữ nguyên hoặc train lại.",
        },
        "dataset_report": {k: report.get(k) for k in ("lang", "task", "reply_chars")},
    }
    write_json(job / "manifest.json", manifest)

    st = load_state()
    st["outstanding_job"] = {
        "path": str(job),
        "created": now(),
        "samples": len(train_rows),
        "manifest": str(job / "manifest.json"),
    }
    st["last_job_samples"] = len(train_rows)
    st["history"].append({"cmd": "job", "at": now(), "path": str(job), "samples": len(train_rows)})
    save_state(st)

    if args.zip:
        archive = shutil.make_archive(str(job / "job"), "zip", root_dir=str(job))
        print(f"JOB ok · {job} · zip: {archive}")
    print(f"JOB ok · {job} · {len(train_rows)} mẫu · {manifest['files']['train.jsonl'][:12]}…")
    return 0


# ------------------------------------------------------------------ TRAIN (local GPU only)

def has_cuda() -> bool:
    if shutil.which("nvidia-smi") is None:
        return False
    try:
        res = subprocess.run(["nvidia-smi", "-L"], capture_output=True, text=True, timeout=15)
        return res.returncode == 0 and "GPU" in res.stdout
    except Exception:
        return False


def auto_eval_after_train(job: Path, args: argparse.Namespace) -> dict:
    """Eval tự động ngay sau khi train xong — mục "eval tự động sau mỗi lần train".

    Nguyên tắc: KHÔNG BAO GIỜ làm chết luồng train. Thiếu API / thiếu bộ đề /
    mạng lỗi ⇒ ghi lý do vào bản ghi rồi đi tiếp, train vẫn tính là thành công.

    Khác `promote`: promote = đổi model đang chạy (có rollback). Hàm này chỉ đo
    model vừa train, lưu điểm, so với baseline và báo admin nếu tụt — để biết
    ngay lần train này tốt lên hay tệ đi mà không phải nhớ chạy tay.
    """
    job = Path(job)
    ggufs = sorted(job.glob("out/**/*.gguf"), key=lambda q: q.stat().st_mtime, reverse=True)
    ggufs += sorted(job.glob("*.gguf"), key=lambda q: q.stat().st_mtime, reverse=True)
    model = args.model or (ggufs[0].stem if ggufs else None)
    rec: dict[str, Any] = {
        "at": now(),
        "job": str(job),
        "gguf": str(ggufs[0]) if ggufs else None,
        "model": model,
    }

    try:
        items = load_golden()
    except SystemExit as exc:
        rec.update(eval="skipped", reason=str(exc))
        return rec

    if not wait_health(args.api, timeout=args.health_timeout):
        rec.update(
            eval="skipped",
            reason=f"API {args.api} không phản hồi /health — bật server rồi chạy "
                   f"`autotrain.py eval --model {model or '<model>'}` để chấm điểm.",
        )
        return rec

    res = run_eval(
        items, "api", model, args.api,
        args.token or os.getenv("CRAZYTOP_TOKEN", ""),
        args.timeout, "good",
    )
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    write_json(STATE_DIR / f"eval-{stamp()}.json", res)
    write_json(STATE_DIR / "eval-latest.json", res)

    st = load_state()
    baseline = st.get("baseline_score")
    delta = None if baseline is None else round(res["score"] - baseline, 1)
    st["last_eval"] = {k: res[k] for k in ("at", "driver", "model", "score", "n", "by_task")}
    if baseline is None:
        # lần eval đầu tiên sau train ⇒ coi như mốc so sánh cho các lần sau
        st["baseline_score"] = res["score"]
        st["baseline"] = {"at": now(), "model": model, "score": res["score"]}
    st["history"].append({"cmd": "train-eval", "at": now(), "score": res["score"], "model": model})
    save_state(st)

    rec.update(eval="done", score=res["score"], baseline=baseline, delta=delta, n=res["n"])
    if args.notify and delta is not None and delta < -args.threshold:
        msg = (
            "⚠️ <b>CRAZYTOP: train xong nhưng eval TỤT</b>\n"
            f"model {model} · điểm {res['score']} (baseline {baseline}, {delta:+})\n"
            "Model đang chạy KHÔNG bị đổi. Xem chi tiết: autotrain.py status"
        )
        notify(args.admin_id, msg)
    return rec


def cmd_train(args: argparse.Namespace) -> int:
    job = Path(args.job) if args.job else None
    if job is None:
        st = load_state()
        pending = (st.get("outstanding_job") or {}).get("path")
        if pending:
            job = Path(pending)
    if job is None or not job.exists():
        print("TRAIN dừng: không có job. Chạy `job` trước.")
        return 2
    if not has_cuda():
        print(
            "TRAIN dừng: máy này không có GPU (VPS Oracle Free không có CUDA).\n"
            f"  Job đã sẵn ở: {job}\n"
            "  Đưa thư mục đó sang máy GPU (Kaggle free / Colab / thuê 4090) rồi chạy train_gpu.py.\n"
            "  Xong thì: autotrain.py promote --gguf <file.gguf> --model crazytop-lora:3b --yes"
        )
        return 5
    cmd = [sys.executable, str(job / "train_gpu.py"), "--data", str(job / "train.jsonl"),
           "--val", str(job / "val.jsonl"), "--out", str(job / "out")]
    print("TRAIN chạy:", " ".join(cmd))
    code = subprocess.call(cmd)
    if code == 0 and not args.no_eval:
        rec = auto_eval_after_train(job, args)
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        write_json(STATE_DIR / f"train-eval-{stamp()}.json", rec)
        if rec.get("eval") == "done":
            print(
                f"EVAL tự động sau train · {rec['model']} · {rec['score']} điểm "
                f"(baseline {rec['baseline']}, delta {rec['delta']}) · {rec['n']} mẫu"
            )
        else:
            print(f"EVAL tự động sau train: bỏ qua — {rec.get('reason', '')}")
    return code


# ------------------------------------------------------------------ PROMOTE

def read_env(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    if not path.exists():
        return out
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.lstrip().startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        out[k.strip()] = v.strip()
    return out


def set_env_keys(path: Path, updates: dict[str, str]) -> str:
    """Sửa .env tại chỗ, trả về nội dung cũ để rollback. Không in giá trị token."""
    old = path.read_text(encoding="utf-8") if path.exists() else ""
    lines = old.splitlines()
    seen: set[str] = set()
    out: list[str] = []
    for line in lines:
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and "=" in stripped:
            key = stripped.split("=", 1)[0].strip()
            if key in updates:
                out.append(f"{key}={updates[key]}")
                seen.add(key)
                continue
        out.append(line)
    for key, val in updates.items():
        if key not in seen:
            out.append(f"{key}={val}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(out).rstrip() + "\n", encoding="utf-8")
    return old


def systemctl(action: str, unit: str) -> bool:
    if shutil.which("systemctl") is None:
        return False
    try:
        res = subprocess.run(["systemctl", action, unit], capture_output=True, text=True, timeout=90)
        return res.returncode == 0
    except Exception:
        return False


def wait_health(url: str, timeout: float = 60.0, interval: float = 2.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(url.rstrip("/") + "/health", timeout=5) as resp:
                if resp.status == 200:
                    body = resp.read().decode("utf-8", "replace")
                    if '"ok"' in body or "true" in body:
                        return True
        except Exception:
            time.sleep(interval)
    return False


def cmd_promote(args: argparse.Namespace) -> int:
    st = load_state()
    gguf = Path(args.gguf) if args.gguf else None
    target_model = args.model
    plan: list[str] = []
    if gguf:
        if not gguf.exists():
            print(f"PROMOTE dừng: không thấy file {gguf}")
            return 2
        plan.append(f"ollama create {target_model} -f Modelfile (FROM {gguf.name})")
    plan += [
        f"backup {ENV_FILE.name} → {ENV_FILE.name}.bak-<ts>",
        f"set MODEL_SMALL={target_model} / MODEL_BIG={target_model}",
        "restart crazytop + crazytop-bot",
        "wait /health",
        f"eval (ngưỡng rollback: -{args.threshold} điểm so baseline)",
        "nếu tụt quá ngưỡng → khôi phục .env cũ + restart lại",
    ]
    if args.dry_run or not args.yes:
        print("PROMOTE (chưa đổi gì — thêm --yes để chạy thật)")
        for step in plan:
            print("  ·", step)
        return 0

    created = True
    if gguf:
        modelfile = gguf.parent / "Modelfile.autotrain"
        modelfile.write_text(MODELFILE.format(gguf_name=gguf.name), encoding="utf-8")
        if shutil.which("ollama") is None:
            print("PROMOTE dừng: máy này không có ollama.")
            return 6
        res = subprocess.run(
            ["ollama", "create", target_model, "-f", str(modelfile)],
            capture_output=True, text=True, timeout=1800,
        )
        created = res.returncode == 0
        print(f"  ollama create: {'ok' if created else 'LỖI'} {res.stdout.strip()[-120:]}")
        if not created:
            return 6

    env_existed = ENV_FILE.exists()
    backup = ENV_FILE.with_name(ENV_FILE.name + f".bak-{stamp()}")
    old_env = set_env_keys(ENV_FILE, {"MODEL_SMALL": target_model, "MODEL_BIG": target_model})
    if env_existed:
        backup.write_text(old_env, encoding="utf-8")
        os.chmod(backup, 0o600)
    else:
        backup = None  # type: ignore[assignment]

    restarted = [u for u in args.services if systemctl("restart", u)]
    print(f"  restart: {restarted or 'không có systemd (bỏ qua)'}")
    healthy = wait_health(args.api, timeout=args.health_timeout)
    print(f"  /health: {'ok' if healthy else 'KHÔNG phản hồi'}")

    items = load_golden()
    res = run_eval(items, "api", target_model, args.api, args.token or os.getenv("CRAZYTOP_TOKEN", ""),
                   args.timeout, "good")
    baseline = st.get("baseline_score")
    delta = None if baseline is None else round(res["score"] - baseline, 1)
    worse = (not healthy) or (delta is not None and delta < -args.threshold)

    STATE_DIR.mkdir(parents=True, exist_ok=True)
    write_json(STATE_DIR / f"eval-{stamp()}.json", res)

    if worse:
        if backup and backup.exists():
            ENV_FILE.write_text(backup.read_text(encoding="utf-8"), encoding="utf-8")
        elif not env_existed:
            ENV_FILE.unlink(missing_ok=True)
            for unit in args.services:
                systemctl("restart", unit)
            wait_health(args.api, timeout=args.health_timeout)
        print(
            f"PROMOTE ROLLBACK · eval {res['score']} (baseline {baseline}, delta {delta}) "
            f"hoặc health lỗi → đã khôi phục .env"
        )
        st["history"].append({"cmd": "promote", "at": now(), "result": "rollback", "score": res["score"]})
        save_state(st)
        return 7

    st["promoted"] = {"at": now(), "model": target_model, "score": res["score"], "baseline": baseline}
    st["last_eval"] = {k: res[k] for k in ("at", "driver", "model", "score", "n", "by_task")}
    st["outstanding_job"] = None
    st["history"].append({"cmd": "promote", "at": now(), "result": "ok", "score": res["score"]})
    save_state(st)
    print(f"PROMOTE ok · model {target_model} · eval {res['score']} (baseline {baseline}, delta {delta})")
    return 0


# ------------------------------------------------------------------ LOOP

def notify(admin_id: int, text: str) -> bool:
    env = read_env(ENV_FILE)
    token = env.get("BOT_TOKEN") or os.getenv("BOT_TOKEN", "")
    if not token or not admin_id:
        return False
    data = json.dumps({"chat_id": admin_id, "text": text[:3500], "parse_mode": "HTML"}).encode("utf-8")
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/sendMessage",
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return resp.status == 200
    except Exception:
        return False


def cmd_loop(args: argparse.Namespace) -> int:
    """Một vòng: collect → build → (đủ mẫu & chưa có job treo) → xuất job → báo admin."""
    st = load_state()
    report: dict[str, Any] = {"at": now()}

    if DB_DEFAULT.exists() or args.db:
        c = argparse.Namespace(
            db=str(Path(args.db) if args.db else DB_DEFAULT), limit=0, json=True,
            min_user=8, min_reply=60, max_reply=9000, quiet=True,
        )
        cmd_collect(c)
        report["collect"] = True
    else:
        report["collect"] = "no_db"

    b = argparse.Namespace(
        json=False, quiet=True, min_user=8, min_reply=60, max_reply=9000, val_split=0.05,
        seed=42, balance="vi=0.6,en=0.4", no_balance=False, min_samples=args.min_samples,
        balance_strict=False, max_share=0.8,
    )
    code = cmd_build(b)
    report["build_exit"] = code
    rows = read_jsonl(TRAIN_FILE)
    report["train_samples"] = len(rows)

    pending = st.get("outstanding_job")
    enough = len(rows) >= args.min_samples
    grew = len(rows) - int(st.get("last_job_samples") or 0) >= args.trigger_new
    report["pending_job"] = bool(pending)
    report["new_since_job"] = len(rows) - int(st.get("last_job_samples") or 0)

    if enough and not pending and (grew or args.force_job):
        j = argparse.Namespace(
            min_samples=args.min_samples, force=False, base=args.base, epochs=2.0, lr=2e-4,
            bs=2, grad_accum=4, max_len=4096, rank=16, zip=True,
        )
        cmd_job(j)
        report["job"] = "created"
        msg = (
            "🧠 <b>CRAZYTOP: job train đã sẵn</b>\n"
            f"{len(rows)} mẫu · {st.get('last_build', {}).get('lang')}\n"
            "Đưa thư mục training/jobs/&lt;mới nhất&gt; lên máy GPU rồi chạy train_gpu.py.\n"
            "Xong: autotrain.py promote --gguf ... --yes"
        )
        report["notified"] = notify(args.admin_id, msg) if args.notify else False
    elif pending:
        report["job"] = "pending_old"
        if args.notify:
            msg = "🧠 CRAZYTOP: vẫn còn job train chưa nhận kết quả. Train xong rồi promote nhé."
            report["notified"] = notify(args.admin_id, msg)
    else:
        report["job"] = "not_enough" if not enough else "wait_new_samples"

    report["state"] = {
        "baseline": st.get("baseline_score"),
        "promoted": st.get("promoted"),
    }
    write_json(STATE_DIR / f"loop-{stamp()}.json", report)
    st["last_loop"] = {k: report[k] for k in ("at", "train_samples", "job", "pending_job")}
    st["history"].append({"cmd": "loop", "at": now(), "job": report["job"], "samples": len(rows)})
    save_state(st)

    if args.json:
        jprint(report)
    else:
        print(
            f"LOOP · mẫu train {len(rows)}/{args.min_samples} · job: {report['job']} · "
            f"chờ nhận: {'có' if pending else 'không'}"
        )
    return 0


# ------------------------------------------------------------------ STATUS

def cmd_status(args: argparse.Namespace) -> int:
    st = load_state()
    report = read_json(REPORT_FILE, {}) or {}
    train_rows = read_jsonl(TRAIN_FILE)
    pending = st.get("outstanding_job")
    info = {
        "root": str(ROOT),
        "state_file": str(STATE_FILE),
        "samples": {"train": len(train_rows), "val": len(read_jsonl(VAL_FILE))},
        "dataset_lang": report.get("lang"),
        "dataset_task": report.get("task"),
        "ready_to_train": report.get("ready_to_train"),
        "outstanding_job": pending,
        "baseline_score": st.get("baseline_score"),
        "last_eval": st.get("last_eval"),
        "promoted": st.get("promoted"),
        "last_loop": st.get("last_loop"),
        "gpu_here": has_cuda(),
        "next_step": "",
    }
    if not train_rows:
        info["next_step"] = "collect → build (chưa có mẫu)"
    elif pending:
        info["next_step"] = "mang job đang treo sang máy GPU chạy train_gpu.py rồi promote"
    elif len(train_rows) < 300:
        info["next_step"] = "thêm hội thoại thật hoặc viết skill .md (dưới 300 mẫu đừng train)"
    elif st.get("baseline_score") is None:
        info["next_step"] = "eval --model <model hiện tại> để lấy baseline"
    else:
        info["next_step"] = "job → train trên GPU → promote"

    if args.json:
        jprint(info)
    else:
        print("CRAZYTOP AUTOTRAIN — trạng thái")
        print(f"  mẫu: train {info['samples']['train']} · val {info['samples']['val']}")
        print(f"  ngôn ngữ: {info['dataset_lang']} · việc: {info['dataset_task']}")
        print(f"  baseline: {info['baseline_score']} · eval gần nhất: {(info['last_eval'] or {}).get('score')}")
        print(f"  job treo: {'CÓ — ' + str((pending or {}).get('path')) if pending else 'không'}")
        print(f"  GPU trên máy này: {'có' if info['gpu_here'] else 'không (đúng như dự kiến trên VPS)'}")
        print(f"  bước tiếp: {info['next_step']}")
    return 0


# ------------------------------------------------------------------ SELFTEST

def _selftest() -> int:
    passed = 0
    failed: list[str] = []
    total = 0

    def ck(name: str, cond: bool) -> None:
        nonlocal passed, total
        total += 1
        if cond:
            passed += 1
        else:
            failed.append(name)

    # 1. nhận ngôn ngữ
    ck("detect_lang vi", detect_lang("Viết kịch bản 60 giây về pha sút phạt của Ronaldo") == "vi")
    ck("detect_lang en", detect_lang("Write a 60 second video script about the free kick") == "en")
    ck("detect_lang zh", detect_lang("请写一个60秒的短视频脚本，讲这次任意球") == "zh")
    ck("detect_lang rỗng", detect_lang("ok") == "")

    # 2. nhận việc
    ck("task hook", infer_task("Cho mình 3 hook cho video này") == "title_hook")
    ck("task script", infer_task("Viết kịch bản video 60 giây") == "video_script")
    ck("task caption", infer_task("Viết caption đăng facebook kèm hashtag") == "caption_social")
    ck("task stats", infer_task("Thống kê chỉ số trận này") == "football_stats")
    ck("task translate", infer_task("Dịch đoạn này sang tiếng Anh") == "translate")

    # 3. cổng chất lượng
    gate = Gate()
    long_ok = "Đây là câu trả lời đủ dài, có số liệu cụ thể, hướng dẫn rõ ràng cho người xem và không lặp lại nội dung."
    ck("gate nhận mẫu tốt", gate.check("Viết kịch bản video 60 giây", long_ok, "vi") == [])
    ck("gate loại quá ngắn", "reply_too_short" in gate.check("Viết kịch bản", "ok", "vi"))
    ck("gate loại placeholder", "placeholder" in gate.check("Viết gì đó", long_ok + " TODO", "vi"))
    ck("gate loại mở bài rác", "banned_opening" in gate.check("Hỏi gì đó", "Dưới đây là " + long_ok, "vi"))
    ck("gate loại lặp", "repetitive" in gate.check(
        "Viết kịch bản video", ("một hai ba bốn năm sáu bảy tám " * 12), "vi"))
    ck("gate loại sai ngôn ngữ", "lang_mismatch" in gate.check(
        "Viết kịch bản video", "This is a complete answer in English with numbers 1 2 3 and details.", "vi"))

    # 4. simhash dedupe
    d = NearDedupe(3)
    h1 = simhash("Viết kịch bản video 60 giây về pha sút phạt của Ronaldo")
    h2 = simhash("Viết kịch bản video 60 giây về pha sút phạt của Ronaldo!")
    h3 = simhash("Thống kê chỉ số trận đấu tối qua")
    d.add(h1)
    ck("dedupe bắt gần trùng", d.is_dup(h2))
    ck("dedupe giữ câu khác", not d.is_dup(h3))

    # 5. correction
    ck("phát hiện sửa lại", looks_like_correction("sai rồi, làm lại đi"))
    ck("không nhầm câu thường", not looks_like_correction("cảm ơn bạn, cho mình thêm 3 hook nữa"))

    # 6. system prompt
    core = load_core()
    sys_text = system_for("vi", core)
    ck("system có Ring 0", "CRAZYTOP" in sys_text)
    ck("system thay LANG_NAME", "{LANG_NAME}" not in sys_text and "Vietnamese" in sys_text)
    ck("system có khoá ngôn ngữ", "Reply ONLY in" in sys_text)

    # 7. eval chấm điểm
    item = {"id": "t1", "lang": "vi", "task": "video_script",
            "needs": ["HOOK", "THÂN", "CTA"], "min_words": 20, "needs_numbers": True,
            "forbid_openings": True}
    good = score_item(item, stub_answer(item, "good"))
    bad = score_item(item, stub_answer(item, "bad"))
    ck("eval mẫu tốt điểm cao", good["score"] >= 80)
    ck("eval mẫu dở điểm thấp", bad["score"] < 40)

    # 8. cân ngôn ngữ
    many = [{"lang": "vi", "user": f"u{i}", "assistant": "a", "task": "other"} for i in range(90)]
    many += [{"lang": "en", "user": f"e{i}", "assistant": "a", "task": "other"} for i in range(30)]
    balanced, dist = balance(many, {"vi": 0.6, "en": 0.4}, seed=1)
    ck("balance mặc định giữ đủ mẫu", len(balanced) == 120)
    strict_out, sdist = balance(many, {"vi": 0.6, "en": 0.4}, seed=1, strict=True)
    ck("balance strict đúng 60/40", abs(sdist.get("en", 0) / len(strict_out) - 0.4) < 0.03)
    ck("balance strict không bịa mẫu", len(strict_out) <= 120)
    skew = [{"lang": "en", "user": f"e{i}", "assistant": "a", "task": "other"} for i in range(300)]
    skew += [{"lang": "vi", "user": f"v{i}", "assistant": "a", "task": "other"} for i in range(50)]
    _, kdist = balance(skew, {"vi": 0.6, "en": 0.4}, seed=1)
    ck("balance cắt ngôn ngữ áp đảo", kdist.get("en", 0) / sum(kdist.values()) <= 0.8)

    # 9. ghi jsonl
    tmp = Path(os.environ.get("TMPDIR", "/tmp")) / f"autotrain-selftest-{os.getpid()}"
    tmp.mkdir(parents=True, exist_ok=True)
    f = tmp / "x.jsonl"
    n = write_jsonl(f, [{"a": 1}, {"a": 2}])
    ck("write_jsonl đếm đúng", n == 2 and len(read_jsonl(f)) == 2)
    ck("sha256 ổn định", sha256_file(f) == sha256_file(f))
    shutil.rmtree(tmp, ignore_errors=True)

    # 10. đọc .env không làm lộ token
    envtmp = Path(os.environ.get("TMPDIR", "/tmp")) / f"autotrain-env-{os.getpid()}.env"
    envtmp.write_text("BOT_TOKEN=secret\nMODEL_SMALL=old\n", encoding="utf-8")
    old = set_env_keys(envtmp, {"MODEL_SMALL": "new", "MODEL_BIG": "new"})
    txt = envtmp.read_text(encoding="utf-8")
    ck("set_env giữ token", "BOT_TOKEN=secret" in txt)
    ck("set_env thay model", "MODEL_SMALL=new" in txt and "MODEL_BIG=new" in txt)
    ck("set_env trả bản cũ", "MODEL_SMALL=old" in old)
    envtmp.unlink()

    print(f"\n{'=' * 60}")
    print(f"KẾT QUẢ: {passed}/{total} pass" + (f"  —  {len(failed)} FAIL" if failed else "  ✅ TẤT CẢ ĐỀU QUA"))
    for name in failed:
        print("  ❌", name)
    print("=" * 60)
    return 1 if failed else 0


# ------------------------------------------------------------------ CLI

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="autotrain", description="Vòng tự động train CRAZYTOP")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("selftest", help="kiểm tra nội bộ, không cần mạng")
    s.set_defaults(func=lambda a: _selftest())

    c = sub.add_parser("collect", help="thu hội thoại từ DB → raw_pairs.jsonl")
    c.add_argument("--db", default=str(DB_DEFAULT))
    c.add_argument("--limit", type=int, default=0)
    c.add_argument("--min-user", type=int, default=8)
    c.add_argument("--min-reply", type=int, default=60)
    c.add_argument("--max-reply", type=int, default=9000)
    c.add_argument("--json", action="store_true")
    c.add_argument("--quiet", action="store_true", help=argparse.SUPPRESS)
    c.set_defaults(func=cmd_collect)

    b = sub.add_parser("build", help="lọc + dedupe + cân ngôn ngữ → train/val")
    b.add_argument("--min-user", type=int, default=8)
    b.add_argument("--min-reply", type=int, default=60)
    b.add_argument("--max-reply", type=int, default=9000)
    b.add_argument("--val-split", type=float, default=0.05)
    b.add_argument("--seed", type=int, default=42)
    b.add_argument("--balance", default="vi=0.6,en=0.4")
    b.add_argument("--no-balance", action="store_true")
    b.add_argument("--balance-strict", action="store_true", help="ép đúng tỉ lệ 60/40 (dataset nhỏ đi)")
    b.add_argument("--max-share", type=float, default=0.8, help="trần 1 ngôn ngữ khi không strict")
    b.add_argument("--min-samples", type=int, default=300)
    b.add_argument("--json", action="store_true")
    b.add_argument("--quiet", action="store_true", help=argparse.SUPPRESS)
    b.set_defaults(func=cmd_build)

    e = sub.add_parser("eval", help="chấm điểm trên bộ đề vàng")
    e.add_argument("--driver", choices=("api", "stub"), default="api")
    e.add_argument("--model", default=None)
    e.add_argument("--api", default=os.getenv("AI_URL", "http://127.0.0.1:8100"))
    e.add_argument("--token", default="")
    e.add_argument("--timeout", type=float, default=120.0)
    e.add_argument("--stub-quality", choices=("good", "bad"), default="good")
    e.add_argument("--only", default="")
    e.add_argument("--limit", type=int, default=0)
    e.add_argument("--strict", action="store_true")
    e.add_argument("--threshold", type=float, default=3.0)
    e.add_argument("--set-baseline", action="store_true")
    e.add_argument("--json", action="store_true")
    e.set_defaults(func=cmd_eval)

    j = sub.add_parser("job", help="xuất job sẵn cho máy GPU")
    j.add_argument("--min-samples", type=int, default=300)
    j.add_argument("--force", action="store_true")
    j.add_argument("--base", default="unsloth/Qwen2.5-3B-Instruct-bnb-4bit")
    j.add_argument("--epochs", type=float, default=2.0)
    j.add_argument("--lr", type=float, default=2e-4)
    j.add_argument("--bs", type=int, default=2)
    j.add_argument("--grad-accum", type=int, default=4)
    j.add_argument("--max-len", type=int, default=4096)
    j.add_argument("--rank", type=int, default=16)
    j.add_argument("--zip", action="store_true")
    j.set_defaults(func=cmd_job)

    t = sub.add_parser("train", help="chạy train (chỉ khi máy có GPU); xong tự eval")
    t.add_argument("--job", default="")
    t.add_argument("--model", default="", help="tên model để eval sau train (mặc định: tên file .gguf)")
    t.add_argument("--api", default=os.getenv("AI_URL", "http://127.0.0.1:8100"))
    t.add_argument("--token", default="")
    t.add_argument("--timeout", type=float, default=120.0)
    t.add_argument("--health-timeout", type=float, default=30.0)
    t.add_argument("--threshold", type=float, default=3.0)
    t.add_argument("--no-eval", action="store_true", help="train xong KHÔNG tự chấm điểm")
    t.add_argument("--notify", action="store_true", help="báo admin khi eval tụt")
    t.add_argument("--admin-id", type=int, default=0)
    t.set_defaults(func=cmd_train)

    pr = sub.add_parser("promote", help="đưa model mới lên, có eval + rollback")
    pr.add_argument("--gguf", default="")
    pr.add_argument("--model", default="crazytop-lora:3b")
    pr.add_argument("--api", default=os.getenv("AI_URL", "http://127.0.0.1:8100"))
    pr.add_argument("--token", default="")
    pr.add_argument("--services", nargs="*", default=["crazytop", "crazytop-bot"])
    pr.add_argument("--threshold", type=float, default=3.0)
    pr.add_argument("--timeout", type=float, default=120.0)
    pr.add_argument("--health-timeout", type=float, default=90.0)
    pr.add_argument("--dry-run", action="store_true")
    pr.add_argument("--yes", action="store_true")
    pr.set_defaults(func=cmd_promote)

    lp = sub.add_parser("loop", help="một vòng tự động (cron/systemd timer)")
    lp.add_argument("--db", default="")
    lp.add_argument("--min-samples", type=int, default=300)
    lp.add_argument("--trigger-new", type=int, default=100)
    lp.add_argument("--base", default="unsloth/Qwen2.5-3B-Instruct-bnb-4bit")
    lp.add_argument("--notify", action="store_true")
    lp.add_argument("--admin-id", type=int, default=int(os.getenv("ADMIN_CHAT_ID", "0") or 0))
    lp.add_argument("--force-job", action="store_true")
    lp.add_argument("--json", action="store_true")
    lp.set_defaults(func=cmd_loop)

    stt = sub.add_parser("status", help="xem trạng thái pipeline")
    stt.add_argument("--json", action="store_true")
    stt.set_defaults(func=cmd_status)
    return p


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if getattr(args, "admin_id", 0) == 0:
        try:
            args.admin_id = int(read_env(ENV_FILE).get("ADMIN_CHAT_ID", "0") or 0)
        except (TypeError, ValueError):
            args.admin_id = 0
    return int(args.func(args) or 0)


if __name__ == "__main__":
    sys.exit(main())
