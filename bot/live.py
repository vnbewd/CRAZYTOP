# -*- coding: utf-8 -*-
"""Hiện câu trả lời kiểu "chảy" — cảm giác trả lời tức thì.

Ý tưởng: không đợi model viết xong mới gửi 1 cục. Có ~30% khối đầu tiên là bot đã gửi
tin nhắn cho user đọc, phần còn lại sửa dần vào chính tin đó (giống ChatGPT gõ chữ).

Vì sao phải giãn cách: Telegram giới hạn tần suất sửa tin. Sửa mỗi token sẽ bị chặn,
nên mặc định 1.2s/lần hoặc khi có thêm ≥40 ký tự.
"""
from __future__ import annotations

import logging
import threading
import time

from . import config, i18n

log = logging.getLogger(__name__)

CURSOR = " ▍"


class LiveAnswer:
    """Bộ vẽ câu trả lời dần dần vào 1 (hoặc nhiều) tin nhắn Telegram."""

    def __init__(self, bot, message, lang: str):
        self.bot = bot
        self.message = message            # tin nhắn gốc của user (để reply_to)
        self.chat_id = message.chat.id
        self.lang = lang
        self.buf = ""                     # toàn bộ chữ đã nhận
        self.offset = 0                   # tin đang hiện bắt đầu từ vị trí nào trong buf
        self.painted = 0                  # đã vẽ tới vị trí nào
        self.msg_id: int | None = None
        self.t0 = time.monotonic()
        self.last_paint = 0.0
        self.placeholder = i18n.t(lang, "ai.thinking")
        self._lock = threading.Lock()
        self._timer: threading.Timer | None = None
        self._done = False

    # ------------------------------------------------------------ public
    @property
    def started(self) -> bool:
        """Đã gửi tin đầu tiên cho user chưa."""
        return self.msg_id is not None

    @property
    def text(self) -> str:
        return self.buf

    def start_priming(self) -> None:
        """Im quá lâu (model chưa nhả chữ) → hiện ngay "đang nghĩ" để user biết bot đã nhận."""
        delay = config.STREAM_PRIME_DELAY
        if delay <= 0 or self._timer is not None:
            return
        t = threading.Timer(delay, self._prime)
        t.daemon = True
        self._timer = t
        t.start()

    def _prime(self) -> None:
        with self._lock:
            if self._done or self.msg_id is not None or self.buf:
                return
            self._send(self.placeholder + CURSOR)
            self.last_paint = time.monotonic()

    def push(self, piece: str) -> None:
        """Nhận thêm chữ từ model và (nếu đủ điều kiện) vẽ ra."""
        if not piece:
            return
        with self._lock:
            self._push(piece)

    def _push(self, piece: str) -> None:
        self.buf += piece

        if self.msg_id is None:
            now = time.monotonic()
            enough = len(self.buf) >= config.STREAM_FIRST_CHARS
            too_slow = (now - self.t0) >= config.STREAM_FIRST_WAIT
            if enough or too_slow:
                self._flush()
            return

        now = time.monotonic()
        waited = now - self.last_paint
        grew = len(self.buf) - self.painted
        if waited >= config.STREAM_EDIT_INTERVAL or grew >= max(config.STREAM_EDIT_MIN_DELTA * 4, 200):
            self._flush()

    def reset(self) -> None:
        """Model gọi tool → phần chữ vừa hiện là nháp, xoá đi làm lại."""
        with self._lock:
            self._reset()

    def _reset(self) -> None:
        self.buf = ""
        self.offset = 0
        self.painted = 0
        if self.msg_id is not None:
            self._edit(self.placeholder + CURSOR)

    def flush(self, final: bool = False) -> None:
        """Vẽ phần mới. final=True: chốt tin cuối, bỏ con trỏ nhấp nháy."""
        with self._lock:
            self._flush(final)

    def _flush(self, final: bool = False) -> None:
        now = time.monotonic()

        # câu trả lời dài hơn 1 tin Telegram → chốt tin hiện tại, mở tin mới
        while len(self.buf) - self.offset > config.STREAM_CHUNK:
            end = self.offset + config.STREAM_CHUNK
            cut = self.buf.rfind("\n", self.offset + config.STREAM_CHUNK // 2, end)
            if cut > self.offset:
                end = cut
            body = self.buf[self.offset:end]
            if self.msg_id is None:
                self._send(body)
            else:
                self._edit(body)
            self.offset = end
            self.painted = end
            self.msg_id = None
            self.last_paint = now

        self._stop_timer()
        body = self.buf[self.offset:]
        if not body and self.msg_id is None:
            # chưa có gì để hiện (model chưa nhả chữ) → hiện "đang nghĩ"
            if final:
                return
            self._send(self.placeholder + CURSOR)
            self.last_paint = time.monotonic()
            return

        text = body if final else body + CURSOR
        if self.msg_id is None:
            self._send(text)
        else:
            self._edit(text)
        self.painted = len(self.buf)
        self.last_paint = time.monotonic()

    def finish(self) -> str:
        """Chốt câu trả lời. Trả về toàn bộ chữ (để lưu DB)."""
        with self._lock:
            self._done = True
            self._stop_timer()
            if not self.buf and self.msg_id is None:
                return ""
            self._flush(final=True)
            return self.buf

    def show(self, text: str) -> str:
        """Hiện nguyên văn `text` vào tin đang có (thay cho "đang nghĩ" / phần nháp).

        Dùng khi model chốt cả câu mà không nhả từng mẩu, hoặc khi phải báo lỗi.
        Trả về phần chưa hiện hết (dài hơn trần 1 tin) để caller gửi tiếp — "" nếu vừa.
        """
        with self._lock:
            self._done = True
            self._stop_timer()
            head = text[: config.STREAM_CHUNK]
            rest = text[len(head):]
            if self.msg_id is None:
                if head:
                    self._send(head)
            elif head:
                self._edit(head)
            self.buf = head
            self.painted = len(head)
            self.offset = 0
            return rest

    def _stop_timer(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None

    # ------------------------------------------------------------ vẽ
    def _send(self, text: str) -> None:
        try:
            sent = self.bot.reply_to(self.message, text, parse_mode=self._mode())
        except Exception:  # noqa: BLE001 — markdown dở dang → gửi chữ thường
            try:
                sent = self.bot.reply_to(self.message, text)
            except Exception as e:  # noqa: BLE001
                log.warning("live: không gửi được tin đầu: %s", e)
                return
        self.msg_id = getattr(sent, "message_id", None) or -1

    def _edit(self, text: str) -> None:
        if not self.msg_id or self.msg_id < 0:
            return
        try:
            self.bot.edit_message_text(
                text=text,
                chat_id=self.chat_id,
                message_id=self.msg_id,
                parse_mode=self._mode(),
            )
        except Exception as e:  # noqa: BLE001
            msg = str(e).lower()
            if "not modified" in msg:
                return
            try:
                self.bot.edit_message_text(text=text, chat_id=self.chat_id, message_id=self.msg_id)
            except Exception as e2:  # noqa: BLE001
                log.debug("live: bỏ 1 lần sửa tin: %s", e2)

    @staticmethod
    def _mode() -> str | None:
        return "Markdown" if config.STREAM_MARKDOWN else None
