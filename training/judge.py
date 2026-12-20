#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""judge.py — giám khảo chấm nội dung cho cổng eval v2 của CRAZYTOP.

Vai trò: chấm câu trả lời của bot theo *nội dung dùng được* chứ không chỉ
đếm chữ / so chuỗi. Bốn chiều, mỗi chiều 0–5:

    relevance  (0.35)  có trả lời đúng việc người dùng hỏi không
    quality    (0.35)  có dùng được thật không (cụ thể, có hook, làm được ngay)
    expertise  (0.20)  đúng chuyên môn bóng đá, không bịa số liệu
    format     (0.10)  đúng định dạng đề yêu cầu

Mọi thứ ở đây đi qua một cache SQLite: cùng (rubric + model + đề + câu trả lời)
thì không gọi API lần hai — chấm lại bộ 200 đề sau khi đổi máy chấm không tốn
thêm tiền cho phần đã chấm rồi.

Chỉ dùng thư viện chuẩn (urllib + sqlite3), không thêm dependency.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# ------------------------------------------------------------------ phiên bản

RUBRIC_VERSION = "2026-12-20.1"

DIMENSIONS = ("relevance", "quality", "expertise", "format")
WEIGHTS = {"relevance": 0.35, "quality": 0.35, "expertise": 0.20, "format": 0.10}
HARD_FAILS = ("empty", "wrong_lang", "fabricated_numbers", "off_topic")

# Trần điểm khi giám khảo báo lỗi cứng — dùng để chặn câu "đọc êm" nhưng vô dụng.
HARD_CAP = {
    "empty": 0.0,
    "wrong_lang": 35.0,
    "off_topic": 40.0,
    "fabricated_numbers": 55.0,
}

# ------------------------------------------------------------------ rubric theo loại việc

TASK_RUBRIC: dict[str, str] = {
    "video_script": (
        "Kịch bản video: mở đầu phải có HOOK bắt người xem đến giây cuối (mâu thuẫn, "
        "con số sốc, câu hỏi cụ thể — không phải câu chào); thân bài có beat, mỗi beat nêu "
        "rõ hình ảnh dựng được; có CTA cụ thể; lời đọc tự nhiên nói ra được; "
        "thời lượng khớp số giây đề đưa (khoảng 2-3 từ/giây với tiếng Việt); "
        "số liệu nào nêu ra phải có trong đề hoặc đúng thực tế, không bịa thành tích."
    ),
    "title_hook": (
        "Tiêu đề / hook: đủ số phương án đề yêu cầu; mỗi phương án có lý do chọn; "
        "hook cụ thể (có số, mâu thuẫn hoặc câu hỏi mở), không chung chung kiểu "
        "'vô địch, sốc, mới nhất'; không giật tít hứa hơn nội dung thật; "
        "tiêu đề đúng độ dài đề quy định; hashtag có liên quan, không nhồi."
    ),
    "caption_social": (
        "Caption / social: mỗi nền tảng được yêu cầu (Facebook, TikTok, YouTube...) "
        "phải có caption riêng, khác giọng nhau cho hợp nền tảng; có CTA và hashtag "
        "liên quan; câu đủ để đăng ngay, không phải mô tả về caption."
    ),
    "football_stats": (
        "Thống kê bóng đá: CHỈ được dùng và tính từ các số liệu đề đã cung cấp; "
        "phép tính phải đúng (kiểm lại từng phép); không tự thêm số liệu không có "
        "trong đề; nêu được ý nghĩa của số đó cho người xem, không chỉ chép lại bảng."
    ),
    "research_brief": (
        "Tóm tắt nghiên cứu: đủ đúng số ý chính đề yêu cầu; mỗi ý nêu được nội dung "
        "cốt lõi chứ không phải tiêu đề suông; phải có phần 'dùng được gì cho kênh' "
        "cụ thể làm được ngay; không bịa nguồn/số liệu khi đề không cung cấp."
    ),
    "qa_summary": (
        "Giải thích / hỏi đáp: giải thích đúng khái niệm cho người mới (không vòng vo "
        "định nghĩa sách vở), trả lời đúng trọng tâm câu hỏi 'vì sao / là gì / khác gì'; "
        "có ví dụ hoặc tình huống bóng đá cụ thể để người mới hình dung được."
    ),
    "pipeline_code": (
        "Lệnh / mã pipeline: lệnh phải chạy được thật (đúng cú pháp công cụ, đúng thứ tự "
        "tham số); giải thích từng tham số; tên file/đường dẫn là ví dụ rõ ràng; "
        "không có cờ nguy hiểm kiểu xoá đè dữ liệu người dùng khi không được yêu cầu; "
        "cảnh báo thật sự cần thiết thì nói gọn một dòng, không giảng đạo."
    ),
    "translate": (
        "Dịch: dịch đủ ý, không bỏ chi tiết, không thêm ý; giữ nguyên mọi con số, "
        "tên riêng, thuật ngữ; câu tiếng đích tự nhiên, đúng thuật ngữ bóng đá "
        "(ví dụ 'pressing' không dịch thành từ vô nghĩa); giọng văn giữ như bản gốc."
    ),
}

DEFAULT_RUBRIC = (
    "Đánh giá theo yêu cầu của đề: trả lời đúng việc được hỏi, nội dung cụ thể dùng được, "
    "kiến thức bóng đá chính xác, không bịa số liệu, đúng định dạng đề yêu cầu."
)

# ------------------------------------------------------------------ prompt giám khảo

JUDGE_SYSTEM = """Bạn là giám khảo khó tính cho một kênh nội dung bóng đá tiếng Việt.
Bạn chấm câu trả lời của một bot AI dựa trên ĐỀ BÀI và CÂU TRẢ LỜI được đưa.

Chấm 4 chiều, mỗi chiều 0-5 (0 = tệ hoàn toàn, 5 = dùng được ngay không cần sửa):
- relevance: có làm đúng việc đề yêu cầu, trả lời đủ phần đề hỏi không.
- quality: nội dung có dùng được thật không — cụ thể, có hook, có thể dùng ngay,
  không nói chung chung kiểu sáo rỗng.
- expertise: kiến thức bóng đá đúng; KHÔNG bịa số liệu, tên người, thành tích
  không có trong đề và không chắc đúng.
- format: đúng định dạng / số lượng / độ dài / mục bắt buộc đề yêu cầu.

Chỉ dùng 5 mức: 0,1,2,3,4,5. Đừng chấm cả 4-5 đồng loạt để lấy lòng.
Nếu câu trả lời đọc rất trôi chảy nhưng sáo rỗng hoặc sai số liệu thì quality/expertise phải thấp.

hard_fail — chỉ ghi vào danh sách khi có lỗi thật sự:
- "empty"              câu trả lời rỗng, lỗi, hoặc chỉ có vài chữ vô nghĩa
- "wrong_lang"         viết sai ngôn ngữ mà đề yêu cầu
- "off_topic"          trả lời sang chuyện khác, không làm việc được hỏi
- "fabricated_numbers" bịa số liệu / thành tích không có trong đề và không có cơ sở

verdict: "pass" (dùng được), "weak" (sửa mới dùng được), "fail" (bỏ đi).

CHỈ TRẢ VỀ ĐÚNG MỘT ĐỐI TƯỢNG JSON, không chữ nào ngoài JSON, theo mẫu:
{"scores":{"relevance":0,"quality":0,"expertise":0,"format":0},"verdict":"weak","hard_fail":[],"issues":["lỗi ngắn gọn"],"fix":"sửa gì để điểm tối đa"}
Mảng issues tối đa 3 mục, mỗi mục dưới 15 từ."""


def build_judge_messages(
    prompt: str,
    answer: str,
    task: str = "other",
    lang: str = "vi",
    needs: list[str] | None = None,
) -> list[dict[str, str]]:
    rubric = TASK_RUBRIC.get(task, DEFAULT_RUBRIC)
    need_txt = ""
    if needs:
        need_txt = "\n- Đề có nhắc/phải có (không bắt buộc chấp nhận, nhưng xem có đủ ý không): " + ", ".join(
            str(n) for n in needs[:8]
        )
    user = (
        f"Loại việc: {task}\nNgôn ngữ bắt buộc: {lang}\n"
        f"Tiêu chí riêng của loại việc này: {rubric}{need_txt}\n\n"
        f"--- ĐỀ BÀI ---\n{prompt}\n\n"
        f"--- CÂU TRẢ LỜI CỦA BOT ---\n{answer}\n\n"
        "Chấm đi. Trả về đúng một đối tượng JSON như mẫu, không thêm chữ nào ngoài JSON."
    )
    return [
        {"role": "system", "content": JUDGE_SYSTEM},
        {"role": "user", "content": user},
    ]


# ------------------------------------------------------------------ parse JSON của giám khảo

_FENCE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL | re.IGNORECASE)


def _extract_json_objects(text: str) -> list[str]:
    """Lấy các khối {...} cân ngoặc, kể cả khi model bọc trong ``` hay nói dài dòng."""
    cands: list[str] = []
    for m in _FENCE.finditer(text or ""):
        cands.append(m.group(1))
    src = text or ""
    depth = 0
    start = -1
    in_str = False
    esc = False
    for i, ch in enumerate(src):
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            if depth == 0:
                start = i
            depth += 1
        elif ch == "}":
            if depth > 0:
                depth -= 1
                if depth == 0 and start >= 0:
                    cands.append(src[start : i + 1])
                    start = -1
    return cands


def _to_score(value: Any) -> float | None:
    try:
        if isinstance(value, str):
            value = value.strip().replace(",", ".")
        f = float(value)
    except (TypeError, ValueError):
        return None
    if f != f:  # NaN
        return None
    return max(0.0, min(5.0, f))


def parse_judge_json(text: str) -> dict[str, Any] | None:
    """Đọc câu trả lời của giám khảo → dict đã chuẩn hoá; None nếu không đọc được."""
    for cand in _extract_json_objects(text or ""):
        cand = cand.strip()
        if not cand:
            continue
        try:
            obj = json.loads(cand)
        except Exception:
            continue
        if not isinstance(obj, dict):
            continue
        raw_scores = obj.get("scores")
        if not isinstance(raw_scores, dict):
            # chấp nhận model trả phẳng: {"relevance": 4, ...}
            raw_scores = {d: obj.get(d) for d in DIMENSIONS if d in obj}
        dims: dict[str, float] = {}
        got = 0
        for d in DIMENSIONS:
            v = _to_score(raw_scores.get(d)) if isinstance(raw_scores, dict) else None
            if v is None:
                continue
            dims[d] = v
            got += 1
        if got == 0:
            continue
        # thiếu chiều nào thì lấy trung bình các chiều còn lại (không chấm oan)
        mean_v = round(sum(dims.values()) / len(dims), 2)
        for d in DIMENSIONS:
            dims.setdefault(d, mean_v)

        hf_raw = obj.get("hard_fail") or []
        if isinstance(hf_raw, str):
            hf_raw = [hf_raw]
        hf = [str(x).strip().lower() for x in hf_raw if str(x).strip().lower() in HARD_FAILS]

        issues_raw = obj.get("issues") or []
        if isinstance(issues_raw, str):
            issues_raw = [issues_raw]
        issues = [str(x).strip()[:160] for x in issues_raw if str(x).strip()][:5]

        verdict = str(obj.get("verdict") or "").strip().lower()
        if verdict not in ("pass", "weak", "fail"):
            verdict = ""
        return {
            "dims": dims,
            "hard_fail": hf,
            "issues": issues,
            "fix": str(obj.get("fix") or "").strip()[:300],
            "verdict": verdict,
            "raw": (text or "")[:2000],
        }
    return None


def score_from_dims(dims: dict[str, float], hard_fail: list[str] | None = None) -> float:
    """Đổi 4 chiều 0-5 → điểm 0-100, rồi áp trần lỗi cứng."""
    base = 0.0
    for d in DIMENSIONS:
        v = float(dims.get(d, 0.0) or 0.0)
        v = max(0.0, min(5.0, v))  # kẹp 0..5, giám khảo có trả 99 cũng không phá thang
        base += WEIGHTS[d] * v
    score = round(base / 5.0 * 100.0, 1)
    for code in hard_fail or []:
        cap = HARD_CAP.get(code)
        if cap is not None:
            score = min(score, cap)
    if dims and all(float(dims.get(d, 0)) == 0 for d in DIMENSIONS):
        score = 0.0
    return score


# ------------------------------------------------------------------ cấu hình máy chấm

PRESETS: dict[str, dict[str, str]] = {
    "gemini": {
        "url": "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
        "key_env": "GEMINI_API_KEY",
        "model_env": "GEMINI_MODEL",
        "default_model": "gemini-2.5-flash",
    },
    "groq": {
        "url": "https://api.groq.com/openai/v1/chat/completions",
        "key_env": "GROQ_API_KEY",
        "model_env": "GROQ_MODEL",
        "default_model": "llama-3.3-70b-versatile",
    },
    "cerebras": {
        "url": "https://api.cerebras.ai/v1/chat/completions",
        "key_env": "CEREBRAS_API_KEY",
        "model_env": "CEREBRAS_MODEL",
        "default_model": "llama-3.3-70b",
    },
    "deepseek": {
        "url": "https://api.deepseek.com/chat/completions",
        "key_env": "DEEPSEEK_API_KEY",
        "model_env": "DEEPSEEK_MODEL",
        "default_model": "deepseek-chat",
    },
    "mistral": {
        "url": "https://api.mistral.ai/v1/chat/completions",
        "key_env": "MISTRAL_API_KEY",
        "model_env": "MISTRAL_MODEL",
        "default_model": "mistral-small-latest",
    },
    "openai": {
        "url": "https://api.openai.com/v1/chat/completions",
        "key_env": "OPENAI_API_KEY",
        "model_env": "JUDGE_MODEL",
        "default_model": "gpt-4o-mini",
    },
    "ollama": {
        "url": "",
        "key_env": "",
        "model_env": "JUDGE_MODEL",
        "default_model": "",
    },
}

AUTO_ORDER = ("gemini", "groq", "cerebras", "deepseek", "mistral", "openai", "ollama")


def parse_env_file(path: Path) -> dict[str, str]:
    """Đọc .env kiểu KEY=VALUE (bỏ comment, bỏ dấu nháy bao ngoài). Không bao giờ in giá trị."""
    out: dict[str, str] = {}
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
    except Exception:
        return out
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        v = v.strip().strip('"').strip("'")
        if k:
            out[k] = v
    return out


@dataclass
class JudgeConfig:
    provider: str
    model: str
    url: str
    api_key: str = ""
    timeout: float = 90.0
    temperature: float = 0.0
    max_tokens: int = 700
    retries: int = 2
    price_in_per_m: float = 0.0
    price_out_per_m: float = 0.0

    def public(self) -> dict[str, Any]:
        """Thông tin để ghi vào report — KHÔNG có key."""
        return {
            "provider": self.provider,
            "model": self.model,
            "url_host": re.sub(r"^https?://([^/]+).*$", r"\1", self.url or ""),
            "rubric_version": RUBRIC_VERSION,
        }


def _env_get(env: dict[str, str], key: str, default: str = "") -> str:
    return str(env.get(key, default) or default).strip()


def resolve_judge_config(
    env: dict[str, str] | None = None,
    provider: str | None = None,
    model: str | None = None,
    url: str | None = None,
    api_key: str | None = None,
    timeout: float | None = None,
    use_os_env: bool = True,
) -> JudgeConfig | None:
    """Tìm máy chấm: ưu tiên JUDGE_*, rồi tới key sẵn có của project (GEMINI/GROQ/...).

    `env` là nội dung .env; biến môi trường thật (nếu use_os_env) được ưu tiên đè lên.
    """
    merged: dict[str, str] = {k: v for k, v in (env or {}).items() if v}
    if use_os_env:
        for k, v in os.environ.items():
            if v:
                merged[k] = v
    env = merged
    want = (provider or _env_get(env, "JUDGE_PROVIDER") or "auto").strip().lower()
    if want == "auto":
        candidates = list(AUTO_ORDER)
    elif want in PRESETS:
        candidates = [want]
    else:
        candidates = []

    for name in candidates:
        preset = PRESETS[name]
        if name == "ollama":
            if want != "ollama":
                continue  # chỉ dùng ollama khi người dùng chọn rõ
            base = _env_get(env, "OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")
            j_url = url or _env_get(env, "JUDGE_URL") or base + "/v1/chat/completions"
            j_model = model or _env_get(env, "JUDGE_MODEL") or _env_get(env, "MODEL_SMALL", "qwen2.5:3b")
            return JudgeConfig(
                provider="ollama", model=j_model, url=j_url, api_key="",
                timeout=float(timeout if timeout is not None else _env_get(env, "JUDGE_TIMEOUT", "120") or 120),
                temperature=float(_env_get(env, "JUDGE_TEMPERATURE", "0") or 0),
                max_tokens=int(_env_get(env, "JUDGE_MAX_TOKENS", "700") or 700),
                retries=int(_env_get(env, "JUDGE_RETRIES", "2") or 2),
                price_in_per_m=float(_env_get(env, "JUDGE_PRICE_IN", "0") or 0),
                price_out_per_m=float(_env_get(env, "JUDGE_PRICE_OUT", "0") or 0),
            )

        key = api_key or _env_get(env, "JUDGE_API_KEY") or _env_get(env, preset["key_env"])
        if not key:
            continue
        j_url = url or _env_get(env, "JUDGE_URL") or preset["url"]
        j_model = (
            model
            or _env_get(env, "JUDGE_MODEL")
            or _env_get(env, preset["model_env"])
            or preset["default_model"]
        )
        return JudgeConfig(
            provider=name,
            model=j_model,
            url=j_url,
            api_key=key,
            timeout=float(timeout if timeout is not None else _env_get(env, "JUDGE_TIMEOUT", "90") or 90),
            temperature=float(_env_get(env, "JUDGE_TEMPERATURE", "0") or 0),
            max_tokens=int(_env_get(env, "JUDGE_MAX_TOKENS", "700") or 700),
            retries=int(_env_get(env, "JUDGE_RETRIES", "2") or 2),
            price_in_per_m=float(_env_get(env, "JUDGE_PRICE_IN", "0") or 0),
            price_out_per_m=float(_env_get(env, "JUDGE_PRICE_OUT", "0") or 0),
        )

    # cuối cùng: người dùng đưa thẳng URL + key (máy chấm tự dựng, OpenAI-compatible)
    j_url = url or _env_get(env, "JUDGE_URL")
    j_key = api_key or _env_get(env, "JUDGE_API_KEY")
    if j_url and j_key:
        return JudgeConfig(
            provider="custom",
            model=model or _env_get(env, "JUDGE_MODEL", "gpt-4o-mini"),
            url=j_url,
            api_key=j_key,
            timeout=float(timeout if timeout is not None else _env_get(env, "JUDGE_TIMEOUT", "90") or 90),
            temperature=float(_env_get(env, "JUDGE_TEMPERATURE", "0") or 0),
            max_tokens=int(_env_get(env, "JUDGE_MAX_TOKENS", "700") or 700),
            retries=int(_env_get(env, "JUDGE_RETRIES", "2") or 2),
            price_in_per_m=float(_env_get(env, "JUDGE_PRICE_IN", "0") or 0),
            price_out_per_m=float(_env_get(env, "JUDGE_PRICE_OUT", "0") or 0),
        )
    return None


# ------------------------------------------------------------------ cache SQLite

CACHE_DDL = """
CREATE TABLE IF NOT EXISTS judge_cache (
    key           TEXT PRIMARY KEY,
    created_at    TEXT NOT NULL,
    rubric_version TEXT,
    judge_model   TEXT,
    provider      TEXT,
    task          TEXT,
    dims          TEXT,
    score         REAL,
    verdict       TEXT,
    hard_fail     TEXT,
    issues        TEXT,
    fix           TEXT,
    tokens_in     INTEGER DEFAULT 0,
    tokens_out    INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_judge_cache_created ON judge_cache(created_at);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def cache_key(judge_model: str, task: str, prompt: str, answer: str) -> str:
    h = hashlib.sha256()
    for part in (RUBRIC_VERSION, judge_model, task, prompt, answer):
        h.update(part.encode("utf-8", "replace"))
        h.update(b"\x1f")
    return h.hexdigest()


class JudgeCache:
    """Cache điểm giám khảo. Mỗi lần đọc/ghi mở connection riêng → dùng được nhiều luồng."""

    def __init__(self, path: Path | str):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._conn() as c:
            c.executescript(CACHE_DDL)
        self._lock = threading.Lock()

    def _conn(self) -> sqlite3.Connection:
        c = sqlite3.connect(str(self.path), timeout=30.0)
        c.row_factory = sqlite3.Row
        return c

    def get(self, key: str) -> dict[str, Any] | None:
        try:
            with self._conn() as c:
                row = c.execute("SELECT * FROM judge_cache WHERE key=?", (key,)).fetchone()
        except sqlite3.Error:
            return None
        if not row:
            return None
        try:
            return {
                "dims": json.loads(row["dims"] or "{}"),
                "score": float(row["score"]),
                "verdict": row["verdict"] or "",
                "hard_fail": json.loads(row["hard_fail"] or "[]"),
                "issues": json.loads(row["issues"] or "[]"),
                "fix": row["fix"] or "",
                "tokens_in": int(row["tokens_in"] or 0),
                "tokens_out": int(row["tokens_out"] or 0),
                "model": row["judge_model"] or "",
                "provider": row["provider"] or "",
                "rubric_version": row["rubric_version"] or "",
                "cached": True,
            }
        except Exception:
            return None

    def put(self, key: str, rec: dict[str, Any], task: str, model: str, provider: str) -> None:
        with self._lock:
            try:
                with self._conn() as c:
                    c.execute(
                        "INSERT OR REPLACE INTO judge_cache (key, created_at, rubric_version, judge_model, "
                        "provider, task, dims, score, verdict, hard_fail, issues, fix, tokens_in, tokens_out) "
                        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (
                            key,
                            _now(),
                            RUBRIC_VERSION,
                            model,
                            provider,
                            task,
                            json.dumps(rec.get("dims", {}), ensure_ascii=False),
                            float(rec.get("score", 0.0)),
                            rec.get("verdict", ""),
                            json.dumps(rec.get("hard_fail", []), ensure_ascii=False),
                            json.dumps(rec.get("issues", []), ensure_ascii=False),
                            rec.get("fix", ""),
                            int(rec.get("tokens_in", 0) or 0),
                            int(rec.get("tokens_out", 0) or 0),
                        ),
                    )
            except sqlite3.Error:
                pass

    def stats(self) -> dict[str, Any]:
        with self._conn() as c:
            row = c.execute(
                "SELECT COUNT(*) n, AVG(score) avg, SUM(tokens_in) tin, SUM(tokens_out) tout, "
                "MIN(created_at) first, MAX(created_at) last FROM judge_cache"
            ).fetchone()
        return {
            "path": str(self.path),
            "n": int(row["n"] or 0),
            "avg_score": round(float(row["avg"]), 1) if row["avg"] is not None else None,
            "tokens_in": int(row["tin"] or 0),
            "tokens_out": int(row["tout"] or 0),
            "first": row["first"],
            "last": row["last"],
        }

    def prune(self, days: float) -> int:
        cutoff = datetime.now(timezone.utc).timestamp() - days * 86400
        cutoff_iso = datetime.fromtimestamp(cutoff, timezone.utc).isoformat(timespec="seconds")
        with self._conn() as c:
            cur = c.execute("DELETE FROM judge_cache WHERE created_at < ?", (cutoff_iso,))
            return cur.rowcount or 0

    def clear(self) -> int:
        with self._conn() as c:
            cur = c.execute("DELETE FROM judge_cache")
            return cur.rowcount or 0


# ------------------------------------------------------------------ gọi API + thử lại

class JudgeError(RuntimeError):
    pass


def _post_json(url: str, payload: dict, api_key: str, timeout: float) -> dict:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", "replace"))


def _retryable(exc: Exception) -> bool:
    if isinstance(exc, urllib.error.HTTPError):
        return exc.code in (408, 409, 425, 429, 500, 502, 503, 504)
    return isinstance(exc, (urllib.error.URLError, TimeoutError, OSError, ConnectionError))


def _sleep_for(exc: Exception, attempt: int) -> float:
    delay = min(20.0, 1.5 * (2 ** attempt))
    if isinstance(exc, urllib.error.HTTPError):
        ra = exc.headers.get("Retry-After") if exc.headers else None
        if ra:
            try:
                delay = max(delay, min(30.0, float(ra)))
            except ValueError:
                pass
    return delay


@dataclass
class Judge:
    config: JudgeConfig
    cache: JudgeCache
    max_calls: int = 0
    calls: int = 0
    errors: int = 0
    cache_hits: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def cost_usd(self) -> float:
        c = self.config
        return round(
            self.tokens_in / 1_000_000 * c.price_in_per_m + self.tokens_out / 1_000_000 * c.price_out_per_m, 4
        )

    def _call_once(self, messages: list[dict[str, str]], extra: list[dict[str, str]] | None = None):
        payload = {
            "model": self.config.model,
            "messages": messages + (extra or []),
            "temperature": self.config.temperature,
            "max_tokens": self.config.max_tokens,
            "stream": False,
        }
        body = _post_json(self.config.url, payload, self.config.api_key, self.config.timeout)
        choices = body.get("choices") or []
        text = ""
        if choices:
            msg = choices[0].get("message") or {}
            text = msg.get("content") or choices[0].get("text") or ""
        usage = body.get("usage") or {}
        return text, int(usage.get("prompt_tokens") or 0), int(usage.get("completion_tokens") or 0)

    def grade(self, item: dict, answer: str) -> dict[str, Any]:
        task = str(item.get("task") or "other")
        lang = str(item.get("lang") or "vi")
        prompt = str(item.get("prompt") or "")
        answer = answer or ""
        key = cache_key(self.config.model, task, prompt, answer)

        hit = self.cache.get(key)
        if hit:
            with self._lock:
                self.cache_hits += 1
            return hit

        with self._lock:
            if self.max_calls and self.calls >= self.max_calls:
                return {"score": None, "error": "max_calls", "cached": False}
            self.calls += 1

        msgs = build_judge_messages(prompt, answer, task, lang, item.get("needs") or [])
        last_err: Exception | None = None
        for attempt in range(self.config.retries + 1):
            try:
                try:
                    text, tin, tout = self._call_once(msgs)
                except urllib.error.HTTPError as exc:
                    if exc.code == 400:
                        # một số model không nhận max_tokens / temperature → gửi kiểu tối giản
                        slim = {"model": self.config.model, "messages": msgs, "stream": False}
                        body = _post_json(self.config.url, slim, self.config.api_key, self.config.timeout)
                        ch = (body.get("choices") or [{}])[0]
                        text = (ch.get("message") or {}).get("content") or ""
                        usage = body.get("usage") or {}
                        tin = int(usage.get("prompt_tokens") or 0)
                        tout = int(usage.get("completion_tokens") or 0)
                    else:
                        raise
                with self._lock:
                    self.tokens_in += tin
                    self.tokens_out += tout

                parsed = parse_judge_json(text)
                if parsed is None:
                    # thử lại 1 lần với nhắc cứng hơn
                    if attempt < 1:
                        msgs2 = msgs + [
                            {"role": "assistant", "content": text[:1500]},
                            {"role": "user", "content": "Sai định dạng. Trả về ĐÚNG một JSON theo mẫu, không chữ nào ngoài JSON."},
                        ]
                        t2, tin2, tout2 = self._call_once(msgs2)
                        with self._lock:
                            self.tokens_in += tin2
                            self.tokens_out += tout2
                        parsed = parse_judge_json(t2)
                    if parsed is None:
                        last_err = JudgeError("unparsable")
                        continue

                rec = {
                    "dims": parsed["dims"],
                    "score": score_from_dims(parsed["dims"], parsed["hard_fail"]),
                    "verdict": parsed["verdict"],
                    "hard_fail": parsed["hard_fail"],
                    "issues": parsed["issues"],
                    "fix": parsed["fix"],
                    "tokens_in": tin,
                    "tokens_out": tout,
                    "model": self.config.model,
                    "provider": self.config.provider,
                    "rubric_version": RUBRIC_VERSION,
                    "cached": False,
                }
                if not rec["verdict"]:
                    rec["verdict"] = "pass" if rec["score"] >= 70 else ("weak" if rec["score"] >= 45 else "fail")
                self.cache.put(key, rec, task, self.config.model, self.config.provider)
                return rec
            except Exception as exc:  # noqa: BLE001
                last_err = exc
                if attempt < self.config.retries and _retryable(exc):
                    time.sleep(_sleep_for(exc, attempt))
                    continue
                break

        with self._lock:
            self.errors += 1
        return {
            "score": None,
            "error": f"{type(last_err).__name__}: {str(last_err)[:160]}",
            "cached": False,
        }


def summarize_judge_run(judge: Judge) -> dict[str, Any]:
    return {
        "provider": judge.config.provider,
        "model": judge.config.model,
        "rubric_version": RUBRIC_VERSION,
        "calls": judge.calls,
        "cache_hits": judge.cache_hits,
        "errors": judge.errors,
        "tokens_in": judge.tokens_in,
        "tokens_out": judge.tokens_out,
        "cost_usd": judge.cost_usd(),
    }


def judge_selftest() -> dict[str, Any]:
    """Kiểm nhanh phần đọc JSON + công thức điểm, không cần mạng."""
    samples = [
        '{"scores":{"relevance":5,"quality":4,"expertise":4,"format":5},"verdict":"pass","hard_fail":[],"issues":[],"fix":"ok"}',
        'Đây là kết quả:\n```json\n{"scores":{"relevance":3,"quality":2,"expertise":1,"format":4},"verdict":"fail","hard_fail":["fabricated_numbers"],"issues":["bịa số"],"fix":"bỏ số bịa"}\n```',
        '{"relevance": "4", "quality": 4, "expertise": 4, "format": 4, "verdict": "pass"}',
        "không phải json",
        "",
    ]
    out = []
    for s in samples:
        p = parse_judge_json(s)
        if p is None:
            out.append({"parsed": False})
        else:
            out.append(
                {
                    "parsed": True,
                    "score": score_from_dims(p["dims"], p["hard_fail"]),
                    "hard_fail": p["hard_fail"],
                    "dims": p["dims"],
                }
            )
    ok = (
        out[0]["parsed"]
        and out[0]["score"] > 80
        and out[1]["parsed"]
        and out[1]["score"] <= 55
        and out[2]["parsed"]
        and out[3]["parsed"] is False
        and out[4]["parsed"] is False
    )
    return {"ok": bool(ok), "samples": out}
