# -*- coding: utf-8 -*-
"""Ring 3.5 — TELEMETRY: biến mỗi lượt gọi API thành một mẫu huấn luyện.

Ý tưởng của bạn: "dùng API key cũng là đang train cho CRAZYTOP".
Đúng, nhưng chỉ khi dữ liệu được ghi ĐÚNG CÁCH. Ghi bừa thì:
  - Dính API key / mật khẩu / số điện thoại của khách → rò rỉ, và mẫu bị loại.
  - Ghi cả lượt model trả lời sai → train ra bản sao hay bịa.
  - Trùng lặp 80% → LoRA học thuộc, hỏng khả năng tổng quát.

Nên file này làm 4 việc, theo đúng thứ tự đó:

1. CHE (redact) trước khi ghi. Không có bước "ghi rồi xoá sau".
2. CHẤM ĐIỂM mỗi mẫu: có tool không, có nguồn không, đúng ngôn ngữ không,
   dài quá ngắn quá không. Điểm thấp thì KHÔNG vào tập train, chỉ nằm ở log.
3. KHỬ TRÙNG (dedup) bằng simhash — 64 bit, so Hamming.
4. XUẤT (export) ra đúng format SFT mà training/gen_sft.py đang dùng:
   {"messages": [{role, content}, ...]} — 1 object / dòng.

Vì sao không ghi thẳng vào training/sft.jsonl: file đó là đầu ra của pipeline
gen_sft (có chunk, có kiểm tra). Ghi thẳng vào = trộn hai nguồn khác schema.
Nên ở đây ghi ra data/telemetry.jsonl, export riêng khi bạn muốn.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

DATA_DIR = Path(os.getenv("CRAZYTOP_TELEMETRY_DIR", "data"))
LOG_FILE = DATA_DIR / "telemetry.jsonl"
GOLD_FILE = DATA_DIR / "telemetry_gold.jsonl"

# bật/tắt: mặc định BẬT (ghi local), nhưng chỉ ảnh hưởng dung lượng đĩa
ENABLED = os.getenv("CRAZYTOP_TELEMETRY", "1") not in {"0", "false", "no"}
# chỉ giữ mẫu đạt ngưỡng này mới vào tập train
MIN_QUALITY = float(os.getenv("CRAZYTOP_TELEMETRY_MIN_QUALITY", "0.55"))

# --- CHÍNH SÁCH CORPUS (bạn chọn phương án ②: lấy TẤT CẢ) ---
#   all         = mọi nhà cung cấp đều vào tập train (kể cả mô hình đóng như Gemini)
#   open_weight = chỉ mô hình open-weight (Groq / Cerebras / Mistral / DeepSeek / Ollama)
# Đổi bằng env, không sửa code. Mặc định "all" theo quyết định của bạn.
CORPUS_POLICY = (os.getenv("CRAZYTOP_CORPUS_POLICY", "all") or "all").strip().lower()
OPEN_WEIGHT_PROVIDERS = frozenset(
    {"groq", "cerebras", "mistral", "deepseek", "ollama", "local", ""}
)


def is_trainable(provider: str, quality: float) -> bool:
    """Một mẫu có được vào tập train không.

    Hai điều kiện, xét theo thứ tự:
      1. chất lượng >= ngưỡng (mẫu rác thì bỏ, bất kể nhà nào)
      2. chính sách corpus: "all" cho qua hết, "open_weight" chỉ nhà mở
    """
    if quality < MIN_QUALITY:
        return False
    if CORPUS_POLICY == "open_weight":
        return (provider or "local").strip().lower() in OPEN_WEIGHT_PROVIDERS
    return True

# ============================================================ 1. CHE DỮ LIỆU

_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    # API key của 6 nhà + kiểu chung (sk-, gsk_, AIza, csk-, hf_)
    (re.compile(r"\b(sk-[A-Za-z0-9_\-]{16,})"), "[KEY]"),
    (re.compile(r"\b(gsk_[A-Za-z0-9_\-]{16,})"), "[KEY]"),
    (re.compile(r"\b(csk-[A-Za-z0-9_\-]{16,})"), "[KEY]"),
    (re.compile(r"\b(AIza[A-Za-z0-9_\-]{20,})"), "[KEY]"),
    (re.compile(r"\b(hf_[A-Za-z0-9]{20,})"), "[KEY]"),
    (re.compile(r"\b(xox[baprs]-[A-Za-z0-9\-]{10,})"), "[TOKEN]"),
    # token Telegram bot: 123456789:AA...
    (re.compile(r"\b\d{8,12}:[A-Za-z0-9_\-]{30,}\b"), "[TG_TOKEN]"),
    # JWT
    (re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}"), "[JWT]"),
    # key=value trong .env / query string
    (
        re.compile(
            r"(?i)\b(api[_-]?key|token|secret|password|passwd|pwd|authorization)"
            r"\s*[=:]\s*[\"']?([^\s\"'&,;]{6,})"
        ),
        r"\1=[REDACTED]",
    ),
    # email
    (re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b"), "[EMAIL]"),
    # số điện thoại VN (+84 / 0 + 9 số)
    (re.compile(r"(?<!\d)(?:\+84|84|0)(?:3|5|7|8|9)\d{8}(?!\d)"), "[PHONE]"),
    # CCCD 12 số / CMND 9 số đứng riêng
    (re.compile(r"(?<!\d)\d{12}(?!\d)"), "[ID12]"),
    # thẻ ngân hàng 16 số
    (re.compile(r"(?<!\d)(?:\d{4}[ \-]?){4}(?!\d)"), "[CARD]"),
    # private key PEM
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S), "[PRIVATE_KEY]"),
    # chuỗi base64 dài (có thể là credential)
    (re.compile(r"\b[A-Za-z0-9+/]{60,}={0,2}\b"), "[B64]"),
]


def redact(text: str) -> str:
    """Che dữ liệu nhạy cảm. Không ném lỗi với đầu vào lạ."""
    if not text:
        return ""
    out = str(text)
    for pat, repl in _PATTERNS:
        out = pat.sub(repl, out)
    return out


# ============================================================ 2. CHẤM ĐIỂM

_OPENING_BAD = ("chắc chắn rồi", "câu hỏi hay", "xin lỗi", "tất nhiên rồi", "dạ vâng ạ")
_VI_CHARS = set("ăâđêôơưàảãáạằẳẵắặầẩẫấậèẻẽéẹềểễếệìỉĩíịòỏõóọồổỗốộờởỡớợùủũúụừửữứựỳỷỹýỵ")


def _vi_ratio(text: str) -> float:
    letters = [c for c in text.lower() if c.isalpha()]
    if not letters:
        return 0.0
    return sum(1 for c in letters if c in _VI_CHARS) / len(letters)


def quality_of(
    user_text: str,
    answer: str,
    *,
    lang: str = "vi",
    tool_trace: list[dict[str, Any]] | None = None,
    provider: str = "local",
) -> tuple[float, list[str]]:
    """Điểm 0..1 + danh sách lý do bị trừ. Cố tình đơn giản, dễ giải thích."""
    reasons: list[str] = []
    score = 1.0
    a = (answer or "").strip()

    if len(a) < 25:
        score -= 0.5
        reasons.append("quá ngắn")
    if len(a) > 6000:
        score -= 0.2
        reasons.append("quá dài")

    low = a.lower()
    for bad in _OPENING_BAD:
        if low.startswith(bad):
            score -= 0.15
            reasons.append(f"mở bài xấu: {bad}")
            break

    if lang == "vi" and a and _vi_ratio(a) < 0.05:
        score -= 0.3
        reasons.append("không phải tiếng Việt")
    if lang == "en" and _vi_ratio(a) > 0.25:
        score -= 0.2
        reasons.append("lẫn tiếng Việt")

    # model tự nhận đã chạy tool nhưng không có tool nào chạy = bịa
    claims = ("đã kiểm tra", "đã xem", "đã tải", "đã mở link", "đã truy cập")
    if any(c in low for c in claims) and not tool_trace:
        score -= 0.35
        reasons.append("nhận đã dùng tool nhưng không có tool")

    # tool lỗi mà vẫn khẳng định như thật
    if tool_trace and any(not t.get("ok") for t in tool_trace):
        if "không có dữ liệu" not in low and "lỗi" not in low and "không lấy được" not in low:
            score -= 0.2
            reasons.append("tool lỗi nhưng không nói rõ")

    # provider cloud trả lời rỗng
    if provider != "local" and not a:
        score = 0.0
        reasons.append("rỗng")

    return max(0.0, min(1.0, round(score, 3))), reasons


# ============================================================ 3. KHỬ TRÙNG

def simhash64(text: str) -> int:
    """Simhash 64 bit trên 3-gram ký tự. Gần như miễn phí, đủ tốt để bắt trùng."""
    t = re.sub(r"\s+", " ", (text or "").lower().strip())
    if not t:
        return 0
    tokens = [t[i : i + 3] for i in range(max(1, len(t) - 2))]
    if not tokens:
        tokens = [t]
    vec = [0] * 64
    for tok in tokens:
        h = int(hashlib.blake2b(tok.encode("utf-8"), digest_size=8).hexdigest(), 16)
        for b in range(64):
            vec[b] += 1 if (h >> b) & 1 else -1
    out = 0
    for b in range(64):
        if vec[b] > 0:
            out |= 1 << b
    return out


def hamming(a: int, b: int) -> int:
    return bin(a ^ b).count("1")


class Deduper:
    """Giữ simhash của các mẫu đã ghi để loại mẫu gần trùng.

    Ngưỡng mặc định 6/64 bit: hai câu khác nhau hoàn toàn thường lệch >20 bit;
    cùng một ý diễn đạt lại thường lệch 0–8 bit.
    """

    def __init__(self, threshold: int = 6) -> None:
        self.threshold = threshold
        self.hashes: list[int] = []

    def add(self, text: str) -> bool:
        """True = mới, False = gần trùng (bỏ)."""
        h = simhash64(text)
        for old in self.hashes:
            if hamming(h, old) <= self.threshold:
                return False
        self.hashes.append(h)
        return True

    def load_from(self, path: Path) -> None:
        if not path.exists():
            return
        try:
            with path.open("r", encoding="utf-8") as f:
                for line in f:
                    try:
                        obj = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    sig = obj.get("simhash")
                    if isinstance(sig, int):
                        self.hashes.append(sig)
        except OSError:
            pass


# ============================================================ 4. GHI / XUẤT

@dataclass
class Sample:
    user_text: str
    answer: str
    lang: str = "vi"
    provider: str = "local"
    model: str = ""
    ttft_ms: float | None = None
    total_ms: float | None = None
    skills: list[str] = field(default_factory=list)
    tool_trace: list[dict[str, Any]] = field(default_factory=list)
    system_prompt: str = ""
    user_id: int | None = None
    ts: float = field(default_factory=time.time)
    quality: float = 0.0
    reasons: list[str] = field(default_factory=list)

    def to_record(self) -> dict[str, Any]:
        msgs: list[dict[str, str]] = []
        if self.system_prompt:
            msgs.append({"role": "system", "content": redact(self.system_prompt)[:20000]})
        msgs.append({"role": "user", "content": redact(self.user_text)[:8000]})
        msgs.append({"role": "assistant", "content": redact(self.answer)[:12000]})
        return {
            "ts": round(self.ts, 3),
            "lang": self.lang,
            "provider": self.provider,
            "model": self.model,
            "ttft_ms": round(self.ttft_ms, 1) if self.ttft_ms else None,
            "total_ms": round(self.total_ms, 1) if self.total_ms else None,
            "skills": self.skills,
            "tools": [
                {"name": t.get("name"), "ok": bool(t.get("ok"))} for t in self.tool_trace
            ],
            "quality": self.quality,
            "reasons": self.reasons,
            "simhash": simhash64(self.user_text + "\n" + self.answer),
            "trainable": is_trainable(self.provider, self.quality),
            "corpus_policy": CORPUS_POLICY,
            "messages": msgs,
        }


_DEDUPER: Deduper | None = None


def _deduper() -> Deduper:
    global _DEDUPER
    if _DEDUPER is None:
        _DEDUPER = Deduper()
        _DEDUPER.load_from(LOG_FILE)
    return _DEDUPER


def record(
    *,
    user_text: str,
    answer: str,
    lang: str = "vi",
    provider: str = "local",
    model: str = "",
    ttft_ms: float | None = None,
    total_ms: float | None = None,
    skills: list[str] | None = None,
    tool_trace: list[dict[str, Any]] | None = None,
    system_prompt: str = "",
    user_id: int | None = None,
) -> dict[str, Any]:
    """Ghi 1 mẫu. KHÔNG BAO GIỜ ném lỗi — telemetry hỏng không được làm chết chat."""
    if not ENABLED:
        return {"ok": False, "skipped": "disabled"}

    try:
        score, reasons = quality_of(
            user_text, answer, lang=lang, tool_trace=tool_trace, provider=provider
        )
        sample = Sample(
            user_text=user_text,
            answer=answer,
            lang=lang,
            provider=provider,
            model=model,
            ttft_ms=ttft_ms,
            total_ms=total_ms,
            skills=skills or [],
            tool_trace=tool_trace or [],
            system_prompt=system_prompt,
            user_id=user_id,
            quality=score,
            reasons=reasons,
        )

        # chống trùng trên chính câu trả lời (không tính system prompt)
        if not _deduper().add(f"{user_text}\n{answer}"):
            return {"ok": False, "skipped": "duplicate", "quality": score}

        rec = sample.to_record()
        LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        with LOG_FILE.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        return {"ok": True, "quality": score, "trainable": rec["trainable"], "reasons": reasons}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


def export_sft(
    limit: int = 5000,
    min_quality: float | None = None,
    only_trainable: bool = True,
) -> dict[str, Any]:
    """Xuất ra file SFT sạch: mỗi dòng {"messages":[...]}.

    Chỉ giữ mẫu đạt ngưỡng + không trùng (khử lại lần nữa, vì file có thể do
    nhiều process ghi).
    """
    min_quality = MIN_QUALITY if min_quality is None else min_quality
    if not LOG_FILE.exists():
        return {"ok": False, "error": f"chưa có {LOG_FILE}"}

    kept: list[dict[str, Any]] = []
    seen = Deduper()
    total = 0
    dropped = {"quality": 0, "duplicate": 0, "bad": 0}

    with LOG_FILE.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            total += 1
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                dropped["bad"] += 1
                continue
            if only_trainable and not obj.get("trainable"):
                dropped["quality"] += 1
                continue
            if float(obj.get("quality") or 0) < min_quality:
                dropped["quality"] += 1
                continue
            msgs = obj.get("messages") or []
            if len(msgs) < 2:
                dropped["bad"] += 1
                continue
            key = "\n".join(m.get("content", "") for m in msgs)
            if not seen.add(key):
                dropped["duplicate"] += 1
                continue
            kept.append({"messages": msgs})
            if len(kept) >= limit:
                break

    GOLD_FILE.parent.mkdir(parents=True, exist_ok=True)
    with GOLD_FILE.open("w", encoding="utf-8") as f:
        for obj in kept:
            f.write(json.dumps(obj, ensure_ascii=False) + "\n")

    return {
        "ok": True,
        "file": str(GOLD_FILE),
        "total_read": total,
        "kept": len(kept),
        "dropped": dropped,
        "min_quality": min_quality,
    }


def stats() -> dict[str, Any]:
    """Thống kê nhanh: bao nhiêu mẫu, bao nhiêu mẫu train được, theo provider."""
    if not LOG_FILE.exists():
        return {"ok": True, "file": str(LOG_FILE), "total": 0}
    total = trainable = 0
    by_provider: dict[str, int] = {}
    by_lang: dict[str, int] = {}
    with LOG_FILE.open("r", encoding="utf-8") as f:
        for line in f:
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            total += 1
            if obj.get("trainable"):
                trainable += 1
            p = obj.get("provider") or "?"
            by_provider[p] = by_provider.get(p, 0) + 1
            lg = obj.get("lang") or "?"
            by_lang[lg] = by_lang.get(lg, 0) + 1
    return {
        "ok": True,
        "file": str(LOG_FILE),
        "total": total,
        "trainable": trainable,
        "ratio": round(trainable / total, 3) if total else 0.0,
        "by_provider": by_provider,
        "by_lang": by_lang,
        "min_quality": MIN_QUALITY,
    }


def iter_records(limit: int = 0) -> Iterable[dict[str, Any]]:
    if not LOG_FILE.exists():
        return
    with LOG_FILE.open("r", encoding="utf-8") as f:
        for i, line in enumerate(f):
            if limit and i >= limit:
                return
            try:
                yield json.loads(line)
            except json.JSONDecodeError:
                continue
