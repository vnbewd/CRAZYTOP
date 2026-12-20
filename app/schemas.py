"""Kiểu dữ liệu dùng chung cho API (tách khỏi server.py để pipeline/cycle import được).

Vì sao tách: `app/pipeline.py` cần ChatIn, mà server.py lại import pipeline →
import vòng. Đặt model ở đây thì cả hai cùng import, không vòng.
"""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class ChatIn(BaseModel):
    message: str
    lang: str = "vi"
    user_id: int = 0
    chat_id: int = 0
    user_name: str = ""
    history: list[dict[str, Any]] = Field(default_factory=list)
    model: str | None = None
    skill: str | None = None          # ép 1 skill cụ thể (nút Công cụ)
    use_memory: bool = True
    save_memory: bool = True
    # "private" = chat riêng (bật hedge cho nhanh) | "group"/"channel" = tuần tự
    chat_type: str = "private"
    # --- v3.2: chế độ chạy ---
    # "chat"   = trả lời bình thường
    # "export" = xuất file .txt (nội dung người dùng muốn, KHÔNG trả lời câu hỏi)
    # "cycle"  = run tự động (hẹn giờ / sự kiện), kết quả đẩy vào outbox
    mode: str = "chat"
    # thông tin trigger cho run tự động: {"source":..,"kind":..,"chat_id":..,"id":..}
    trigger: dict[str, Any] | None = None
    # khối hướng dẫn thêm do server/pipeline chèn (vd khối xuất file)
    context: str = ""


class MemIn(BaseModel):
    user_id: int
    text: str
    kind: str = "note"
    tags: str = ""


class MemQuery(BaseModel):
    user_id: int
    query: str
    limit: int = 8


class TimerIn(BaseModel):
    user_id: int
    chat_id: int
    when: str
    payload: str
    kind: str = "remind"
    repeat_secs: int = 0
    lang: str = "vi"


class EventIn(BaseModel):
    payload: str
    source: str = "api"
    etype: str = "message"
    dedupe_key: str | None = None
    user_id: int = 0
    chat_id: int = 0
    lang: str = "vi"


class OutboxIn(BaseModel):
    chat_id: int
    text: str = ""
    kind: str = "message"
    file_name: str = ""
    caption: str = ""
    user_id: int = 0
    reply_to: int = 0
    origin: str = "api"
