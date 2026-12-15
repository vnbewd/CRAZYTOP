"""Ring 0 — ghép system prompt hoàn chỉnh cho 1 lượt gọi model.

Nguyên tắc: LUÔN chỉ 1 system message (template qwen/ollama lỗi khi có 2).
Thứ tự ghép: Ring 0 (cố định) → Ring 1 (skill pack) → Ring 3 (bộ nhớ) → khoá ngôn ngữ.

Ring 2 (tool) không nằm trong prompt dạng văn bản — nó đi qua trường `tools`
của Ollama API. Nhưng §5 trong Ring 0 vẫn liệt kê để model biết mình có gì.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

CORE_FILE = Path(os.getenv("CORE_PROMPT_FILE", Path(__file__).with_name("system_prompt.txt")))
LANG_NAME = {
    "vi": "Vietnamese (tiếng Việt)",
    "en": "English",
    "zh": "Simplified Chinese (简体中文)",
}
MAX_MEMORY_CHARS = int(os.getenv("PROMPT_MAX_MEMORY_CHARS", "1800"))
MAX_SKILL_CHARS = int(os.getenv("PROMPT_MAX_SKILL_CHARS", "6000"))

_cache: dict[str, tuple[float, str]] = {}


def _read_core() -> str:
    """Đọc Ring 0, cache theo mtime (sửa file là tự nạp lại, không cần restart)."""
    mtime = CORE_FILE.stat().st_mtime
    hit = _cache.get("core")
    if hit and hit[0] == mtime:
        return hit[1]
    raw = CORE_FILE.read_text(encoding="utf-8")
    return raw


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
    mtime = CORE_FILE.stat().st_mtime
    hit = _cache.get("core")
    if hit and hit[0] == mtime:
        return hit[1]
    text = extract_block(_read_core())
    _cache["core"] = (mtime, text)
    return text


def build_system_prompt(
    lang: str = "vi",
    skills: list[dict] | None = None,
    memory_block: str = "",
    user_name: str = "",
) -> str:
    """Ghép 1 system message duy nhất. Không trả về list, tránh lỗi template."""
    lang = lang if lang in LANG_NAME else "vi"
    parts = [core_prompt().replace("{LANG_NAME}", LANG_NAME[lang])]

    if user_name:
        parts.append(f"## NGƯỜI DÙNG HIỆN TẠI\nTên hiển thị: {user_name}")

    if skills:
        buf = ["## KỸ NĂNG ĐANG NẠP (Ring 1)"]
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

    if memory_block:
        parts.append("## BỘ NHỚ LIÊN QUAN (Ring 3)\n" + memory_block[:MAX_MEMORY_CHARS])

    parts.append(
        f"## KHOÁ NGÔN NGỮ LƯỢT NÀY\n"
        f"IMPORTANT: Reply ONLY in {LANG_NAME[lang]}. "
        "Do not switch language even if the user writes in another language. "
        "Keep formatting and emojis."
    )
    return "\n\n".join(parts)
