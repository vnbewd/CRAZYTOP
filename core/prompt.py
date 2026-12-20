"""Ring 0 — ghép system prompt hoàn chỉnh cho 1 lượt gọi model.

Nguyên tắc: LUÔN chỉ 1 system message (template qwen/ollama lỗi khi có 2).
Thứ tự ghép: Ring 0 (cố định) → Ring 1 (skill pack) → Ring 3 (bộ nhớ) → khoá ngôn ngữ.

Ring 2 (tool) không nằm trong prompt dạng văn bản — nó đi qua trường `tools`
của Ollama API. Nhưng §5 trong Ring 0 vẫn liệt kê để model biết mình có gì.

v3.1: Ring 0 có 2 bản ngôn ngữ (vi/en). Bản EN tiết kiệm ~30% token vì tiếng Việt
bị tokenizer cắt vụn (nhiều dấu). Bật/tắt bằng biến môi trường CORE_PROMPT_LANG,
mặc định "en". Bản VI vẫn giữ nguyên để rollback tức thì (không cần sửa code).
Tiêu đề các khối Ring 1/3 đổi theo ngôn ngữ Ring 0 để model thấy tên khối khớp
với thứ nó đọc trong §4/§6/§11.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

_HERE = Path(__file__).with_name
# Đường dẫn tuyệt đối vẫn thắng (giữ tương thích cấu hình cũ), nếu không thì
# chọn theo CORE_PROMPT_LANG.
_EXPLICIT = os.getenv("CORE_PROMPT_FILE", "")
CORE_LANG = (os.getenv("CORE_PROMPT_LANG", "en") or "en").strip().lower()
if CORE_LANG not in ("vi", "en"):
    CORE_LANG = "en"
CORE_FILE = Path(_EXPLICIT) if _EXPLICIT else _HERE(
    f"system_prompt{'' if CORE_LANG == 'vi' else '.en'}.txt"
)
# Bản EN thiếu (hoặc bị xoá khi deploy) ⇒ tự lùi về VI, không chết server.
if not CORE_FILE.exists():
    CORE_LANG = "vi"
    CORE_FILE = _HERE("system_prompt.txt")

LANG_NAME = {
    "vi": "Vietnamese (tiếng Việt)",
    "en": "English",
    "zh": "Simplified Chinese (简体中文)",
}
MAX_MEMORY_CHARS = int(os.getenv("PROMPT_MAX_MEMORY_CHARS", "2400"))
MAX_SKILL_CHARS = int(os.getenv("PROMPT_MAX_SKILL_CHARS", "6000"))

# Tiêu đề khối phụ — phải khớp ngôn ngữ Ring 0 (xem §4/§6/§11 của file core).
_HEAD = {
    "vi": {
        "user": "## NGƯỜI DÙNG HIỆN TẠI\nTên hiển thị: {name}",
        "skills": "## KỸ NĂNG ĐANG NẠP (Ring 1)",
        "memory": "## BỘ NHỚ LIÊN QUAN (Ring 3)\n",
        "lock": (
            "## KHOÁ NGÔN NGỮ LƯỢT NÀY\n"
            "IMPORTANT: Reply ONLY in {lang}. "
            "Do not switch language even if the user writes in another language. "
            "Keep formatting and emojis."
        ),
    },
    "en": {
        "user": "## CURRENT USER\nDisplay name: {name}",
        "skills": "## LOADED SKILLS (Ring 1)",
        "memory": "## RELATED MEMORY (Ring 3)\n",
        "lock": (
            "## LANGUAGE LOCK FOR THIS TURN\n"
            "IMPORTANT: Reply ONLY in {lang}. "
            "Do not switch language even if the user writes in another language. "
            "Keep formatting and emojis."
        ),
    },
}

_cache: dict[str, tuple[float, str]] = {}


def head(key: str) -> str:
    return _HEAD.get(CORE_LANG, _HEAD["en"])[key]


def _read_core() -> str:
    """Đọc Ring 0 thô (có cả phần ghi chú ngoài marker)."""
    return CORE_FILE.read_text(encoding="utf-8")


def extract_block(raw: str) -> str:
    """Lấy phần giữa [BEGIN PROMPT] và [END PROMPT] — chỉ khớp marker ĐỨNG RIÊNG 1 DÒNG.

    (Bản đầu dùng find() nên bị dính dòng ghi chú có nhắc tên marker → cắt còn 2 ký tự.)
    """
    m = re.search(r"^\[BEGIN PROMPT\]\s*$", raw, re.M)
    n = re.search(r"^\[END PROMPT\]\s*$", raw, re.M)
    if not m or not n or n.start() <= m.start():
        return raw.strip()
    return raw[m.end() : n.start()].strip()


def core_prompt() -> str:
    """Ring 0 đã cắt marker, cache theo (đường dẫn, mtime) — sửa file là tự nạp lại."""
    key = str(CORE_FILE)
    try:
        stamp = CORE_FILE.stat().st_mtime
    except FileNotFoundError:
        # Thiếu bản EN thì rơi về bản VI, đừng để bot chết vì 1 file prompt.
        alt = _HERE("system_prompt.txt")
        if not alt.exists():
            raise
        return extract_block(alt.read_text(encoding="utf-8"))
    hit = _cache.get(key)
    if hit and hit[0] == stamp:
        return hit[1]
    text = extract_block(_read_core())
    _cache[key] = (stamp, text)
    return text


def build_system_prompt(
    lang: str = "vi",
    skills: list[dict] | None = None,
    memory_block: str = "",
    user_name: str = "",
    work_block: str = "",
    extra_block: str = "",
) -> str:
    """Ghép 1 system message duy nhất. Không trả về list, tránh lỗi template.

    work_block: khối "VIỆC ĐANG DỞ / OPEN TASKS" — đặt TRƯỚC bộ nhớ vì §11 coi nó
    là việc của chính mình đang làm dở, ưu tiên cao hơn ghi chú rời.
    extra_block: khối hướng dẫn chèn CUỐI (sau khoá ngôn ngữ) — dùng cho chế độ
    xuất file / run tự động. Đặt cuối vì nó là mệnh lệnh cho ĐÚNG lượt này, phải
    nằm sát câu người dùng nhất để model nhỏ không bỏ qua.
    """
    lang = lang if lang in LANG_NAME else "vi"
    parts = [core_prompt().replace("{LANG_NAME}", LANG_NAME[lang])]

    if user_name:
        parts.append(head("user").format(name=user_name))

    if skills:
        buf = [head("skills")]
        used = 0
        for sk in skills:
            body = (sk.get("body") or "").strip()
            if not body:
                continue
            chunk = f"### SKILL: {sk.get('name')} — {sk.get('title', '')}\n{body}"
            if used + len(chunk) > MAX_SKILL_CHARS:
                break
            buf.append(chunk)
            used += len(chunk)
        if len(buf) > 1:
            parts.append("\n\n".join(buf))

    if work_block:
        parts.append(work_block[: max(400, MAX_MEMORY_CHARS // 2)])

    if memory_block:
        parts.append(head("memory") + memory_block[:MAX_MEMORY_CHARS])

    parts.append(head("lock").format(lang=LANG_NAME[lang]))

    if extra_block.strip():
        parts.append(extra_block.strip())

    return "\n\n".join(parts)
