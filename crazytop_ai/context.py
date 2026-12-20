"""Ước lượng token và cắt context.

Không gọi tokenizer của từng provider (mỗi nhà một bộ, tải về rất nặng).
Dùng ước lượng an toàn: tiếng Việt ~2.6 ký tự/token, tiếng Anh ~4.
Lấy mức bảo thủ 2.6 để không bao giờ gửi vượt context.
"""
from __future__ import annotations

import re
from typing import Any

CHARS_PER_TOKEN = 2.6
_WORD = re.compile(r"\S+")


def estimate_tokens(text: str) -> int:
    if not text:
        return 0
    # ước lượng theo ký tự là chính; cộng nhẹ theo số từ để bắt trường hợp
    # toàn khoảng trắng / ký tự đặc biệt.
    by_chars = len(text) / CHARS_PER_TOKEN
    by_words = len(_WORD.findall(text)) * 1.3
    return int(max(by_chars, by_words))


def messages_tokens(messages: list[dict[str, Any]]) -> int:
    # +4 token overhead mỗi message theo chuẩn chat format
    return sum(estimate_tokens(m.get("content", "")) + 4 for m in messages)


def build_context(
    history: list[dict[str, Any]],
    system_prompt: str | None,
    user_text: str,
    *,
    max_context: int,
    max_messages: int = 24,
    reserve_tokens: int = 700,
) -> tuple[list[dict[str, Any]], int]:
    """Ghép system + lịch sử + câu hỏi mới, cắt bớt nếu vượt context.

    Chiến lược: giữ system prompt và tin nhắn mới nhất, bỏ dần tin cũ nhất.
    Trả về (messages, số_message_bị_cắt).
    """
    msgs: list[dict[str, Any]] = []
    if system_prompt:
        msgs.append({"role": "system", "content": system_prompt})

    tail: list[dict[str, Any]] = []
    for m in history[-max_messages:]:
        role = m.get("role", "user")
        if role not in ("user", "assistant"):
            continue
        tail.append({"role": role, "content": m.get("content", "")})

    tail.append({"role": "user", "content": user_text})

    budget = max(512, max_context - reserve_tokens - estimate_tokens(system_prompt or ""))
    trimmed = 0
    while tail and messages_tokens(tail) > budget:
        # cắt từ đầu, nhưng luôn giữ tin mới nhất
        if len(tail) == 1:
            # câu hỏi quá dài: cắt bớt nội dung chứ không bỏ
            keep = int(budget * CHARS_PER_TOKEN)
            tail[0]["content"] = tail[0]["content"][:keep]
            break
        tail.pop(0)
        trimmed += 1

    return msgs + tail, trimmed
