"""Pipeline 1 lượt chat: dựng 4 vòng → chạy vòng lặp tool → ghi log.

Tách khỏi app/server.py để:
  - `/chat` (HTTP) và các run tự động (hẹn giờ / sự kiện) dùng CHUNG một não,
    không có 2 bản logic trôi khác nhau.
  - server.py không phình thêm route.

4 vòng (Ring 0..3) + khoá ngôn ngữ:
  Ring 0 prompt hệ thống · Ring 1 skill theo câu hỏi · Ring 2 tool · Ring 3 memory
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.brain import brain  # noqa: E402
from app.routing import pick_model  # noqa: E402
from app.schemas import ChatIn  # noqa: E402
from app.tools import TOOL_SPECS, call_tool  # noqa: E402
from core import toolgate  # noqa: E402
from core import memory, skills  # noqa: E402
from core.prompt import build_system_prompt  # noqa: E402

MAX_ROUNDS = int(os.getenv("MAX_TOOL_ROUNDS", "6"))
MAX_HISTORY = int(os.getenv("MAX_HISTORY_TURNS", "20"))

try:
    from app import telemetry  # noqa: E402
except Exception as _te:  # noqa: BLE001
    telemetry = None  # type: ignore[assignment]
    print(f"[telemetry] tắt: {_te}")


# ---------------------------------------------------------------- khối chèn thêm

# Dùng khi người dùng yêu cầu XUẤT FILE .txt (mode="export").
# Vì sao phải là "system block" riêng chứ không chỉ sửa câu người dùng: model 3b/7b
# rất hay "trả lời" câu yêu cầu thay vì viết nội dung — prompt hệ thống đè mạnh hơn.
EXPORT_BLOCK = """### 13. EXPORT MODE (chế độ xuất file .txt)
Người dùng đã yêu cầu XUẤT RA FILE .txt. Ở lượt này bạn KHÔNG phải trợ lý trò chuyện.
Nhiệm vụ duy nhất: viết RA ĐÚNG nội dung tài liệu mà người dùng muốn, để hệ thống lưu thành .txt.

QUY TẮC CỨNG:
- KHÔNG trả lời câu hỏi, KHÔNG hỏi lại, KHÔNG xin lỗi, KHÔNG giải thích.
- KHÔNG viết "Dưới đây là…", "Đây là file…", "Mình đã tạo…", "Bạn có thể…".
- KHÔNG bọc trong ``` và KHÔNG dùng markdown (không **, không #, không bảng).
- KHÔNG nhắc lại yêu cầu của người dùng, KHÔNG mô tả bạn đang làm gì.
- Viết bằng ngôn ngữ người dùng đang dùng; nội dung phải ĐẦY ĐỦ như một tài liệu thật:
  mở bài → các phần có tiêu đề ngắn → kết. Càng cụ thể càng tốt, không lan man.
- Nếu yêu cầu mơ hồ thì cứ viết bản hợp lý nhất theo ngữ cảnh, KHÔNG hỏi lại.
- Xuất ra là toàn bộ nội dung, không phải dàn ý, không phải "…".
- TUYỆT ĐỐI KHÔNG chép lại câu người dùng vừa viết. Câu "xuất file txt …" là MỆNH LỆNH,
  không phải nội dung tài liệu. Nếu người dùng nói "nội dung bạn muốn viết" thì TỰ CHỌN
  một chủ đề hữu ích và viết về nó.
- Độ dài: tối thiểu 250 từ (bài ngắn) hoặc 600 từ nếu là kế hoạch/hướng dẫn/báo cáo.
  Quá ngắn hoặc chỉ 1-2 câu = chưa đạt, phải viết tiếp.

Bắt đầu xuất NGAY dòng đầu tiên là nội dung tài liệu."""

# Dùng khi run được kích hoạt bởi hẹn giờ / sự kiện (không có người ngồi chờ).
TRIGGER_BLOCK = """### 14. AUTONOMOUS RUN (run tự động)
Run này do hệ thống kích hoạt, không phải người dùng vừa nhắn.
- Nguồn kích hoạt: {source} / {kind}
- Nội dung cần xử lý: {payload}

Hãy làm đúng việc đó và trả về DUY NHẤT nội dung cần gửi cho người dùng.
Không mô tả hệ thống, không nói "tôi là trợ lý", không hỏi lại nếu không thật cần.
Nếu cần thêm dữ liệu thì dùng tool."""


# ---------------------------------------------------------------- dựng messages

def build_messages(body: ChatIn) -> tuple[str, list[dict], list[dict[str, Any]], str, str]:
    """Dựng 4 vòng: Ring 0 (prompt) + Ring 1 (skill) + Ring 3 (memory) + khoá ngôn ngữ."""
    lang = body.lang if body.lang in ("vi", "en", "zh") else "vi"
    memory.current_user.set(body.user_id or 0)
    memory.current_chat.set(body.chat_id or 0)
    memory.current_lang.set(lang)

    if body.skill:
        chosen = [s for s in skills.load_all() if s["name"] == body.skill]
    else:
        chosen = skills.pick(body.message)

    mem_block = (
        memory.context_block(body.message, body.user_id)
        if body.use_memory and body.user_id
        else ""
    )
    work = memory.work_block(body.user_id) if body.use_memory and body.user_id else ""

    extra = (body.context or "").strip()
    if (body.mode or "chat") == "export":
        extra = f"{EXPORT_BLOCK}\n\n{extra}".strip()
    if body.trigger:
        t = body.trigger or {}
        extra = (
            f"{extra}\n\n"
            + TRIGGER_BLOCK.format(
                source=t.get("source", "timer"),
                kind=t.get("kind", "remind"),
                payload=(body.message or "").strip(),
            )
        ).strip()

    system = build_system_prompt(
        lang=lang,
        skills=chosen,
        memory_block=mem_block,
        user_name=body.user_name,
        work_block=work,
        extra_block=extra,
    )

    model = body.model or pick_model(body.message)
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": system},
        *body.history[-MAX_HISTORY:],
        {"role": "user", "content": body.message},
    ]
    return lang, chosen, messages, model, mem_block


def log_turn(user_id: int, question: str, answer: str) -> None:
    """Lưu cả câu hỏi lẫn câu trả lời vào memory_log.

    Vì sao lưu cả câu trả lời: lớp recall (core/memory.py) đọc lại log này để
    "nhớ việc" qua nhiều phiên. Chỉ lưu câu hỏi thì model biết đã bàn gì nhưng
    không biết mình đã chốt/hứa gì. Cắt 300 ký tự cho nhẹ.
    """
    if not user_id:
        return
    try:
        memory.log("chat", (question or "")[:300], user_id=user_id)
        if answer:
            memory.log("reply", answer[:300], user_id=user_id)
    except Exception:  # noqa: BLE001 — log không bao giờ được làm hỏng chat
        pass


async def _complete(model: str, messages: list[dict[str, Any]]) -> dict:
    return await brain.complete(messages, model_hint=model, tool_specs=TOOL_SPECS)


# ---------------------------------------------------------------- 1 lượt

async def run_turn(body: ChatIn) -> dict:
    """Chạy 1 lượt: trả lời + tool loop + ghi nhớ + telemetry."""
    lang, chosen, messages, model, mem_block = build_messages(body)
    trace: list[dict[str, Any]] = []

    for _ in range(MAX_ROUNDS):
        msg = await _complete(model, messages)
        calls = msg.get("tool_calls") or []
        if not calls:
            answer = msg.get("content", "")
            if body.save_memory and body.user_id:
                log_turn(body.user_id, body.message, answer)
            if telemetry is not None:
                try:
                    telemetry.record(
                        user_text=body.message,
                        answer=answer,
                        lang=lang,
                        provider=brain.provider,
                        model=model,
                        skills=skills.names(chosen),
                        tool_trace=trace,
                        system_prompt=messages[0].get("content", "") if messages else "",
                        user_id=body.user_id,
                    )
                except Exception:  # noqa: BLE001
                    pass
            return {
                "answer": answer,
                "model": model,
                "provider": brain.provider,
                "lang": lang,
                "skills": skills.names(chosen),
                "memory_used": bool(mem_block),
                "trace": trace,
            }

        messages.append(msg)
        for tc in calls:
            fn = tc.get("function", {})
            name = fn.get("name", "")
            args = fn.get("arguments") or {}
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except json.JSONDecodeError:
                    args = {}
            verdict = toolgate.check(name)
            if verdict["allowed"]:
                result = await call_tool(name, args)
                trace.append(
                    {
                        "tool": name,
                        "args": args,
                        "ok": result.get("ok"),
                        "mode": verdict["mode"],
                        "preview": str(result)[:240],
                    }
                )
            else:
                # chặn Ở TẦNG CODE: tool không được gọi, model chỉ nhận thông báo
                result = {"ok": False, "blocked": True, "error": verdict["reason"]}
                trace.append(
                    {
                        "tool": name,
                        "args": args,
                        "ok": False,
                        "blocked": True,
                        "mode": verdict["mode"],
                        "preview": verdict["reason"][:240],
                    }
                )
            messages.append(
                {
                    "role": "tool",
                    "name": name,
                    "content": json.dumps(result, ensure_ascii=False)[:20000],
                }
            )

    # chạm trần tool → buộc trả lời bằng dữ liệu đã có
    messages.append(
        {
            "role": "user",
            "content": "Đã chạm giới hạn công cụ. Hãy trả lời bằng những gì đã có, nêu rõ phần còn thiếu.",
        }
    )
    final = await _complete(model, messages)
    answer = final.get("content", "")
    if body.save_memory and body.user_id and answer:
        log_turn(body.user_id, body.message, answer)
    return {
        "answer": answer,
        "model": model,
        "lang": lang,
        "skills": skills.names(chosen),
        "trace": trace,
        "truncated": True,
    }


async def run_autonomous(text: str, *, lang: str = "vi", user_id: int = 0,
                         chat_id: int = 0, trigger: dict | None = None) -> str:
    """Chạy 1 run tự động (hẹn giờ / sự kiện) và trả về nội dung cần gửi."""
    body = ChatIn(
        message=text,
        lang=lang,
        user_id=user_id,
        chat_id=chat_id,
        trigger=trigger or {"source": "timer", "kind": "remind"},
        chat_type="private",
    )
    out = await run_turn(body)
    return (out.get("answer") or "").strip()
