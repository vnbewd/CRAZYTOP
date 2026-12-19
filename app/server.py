"""CRAZYTOP Tier 1 v2.1 — API server + vòng lặp tool + 4 vòng kiến trúc.

Luồng 1 request /chat:
    Ring 0 (core prompt)  +  Ring 1 (skill chọn theo câu hỏi)
  + Ring 3 (memory liên quan)  +  khoá ngôn ngữ UI
  → Ollama (3b hoặc 7b) → nếu có tool_calls → Ring 2 tools → lặp ≤ 6 lượt → trả answer

Chạy: uvicorn app.server:app --host 127.0.0.1 --port 8100
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

# cho phép import "core.*" dù chạy bằng uvicorn từ thư mục project
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.brain import brain  # noqa: E402
from app.routing import pick_model  # noqa: E402
from app.tools import TOOL_SPECS, call_tool  # noqa: E402
from core import memory, skills  # noqa: E402
from core.prompt import build_system_prompt  # noqa: E402

# Telemetry: biến mỗi lượt gọi API thành mẫu huấn luyện (đã che dữ liệu).
# Import lỗi không được làm chết server — chat vẫn phải chạy.
try:
    from app import telemetry  # noqa: E402
except Exception as _te:  # noqa: BLE001
    telemetry = None  # type: ignore[assignment]
    print(f"[telemetry] tắt: {_te}")

OLLAMA = os.getenv("OLLAMA_URL", "http://127.0.0.1:11434")
TOKEN = os.getenv("CRAZYTOP_TOKEN", "")
MAX_ROUNDS = int(os.getenv("MAX_TOOL_ROUNDS", "6"))
KEEP_ALIVE = os.getenv("OLLAMA_KEEP_ALIVE", "30m")
NUM_CTX = int(os.getenv("OLLAMA_NUM_CTX", "4096"))
TEMPERATURE = float(os.getenv("OLLAMA_TEMPERATURE", "0.3"))
MAX_HISTORY = int(os.getenv("MAX_HISTORY_TURNS", "20"))

app = FastAPI(title="CRAZYTOP Tier1", version="2.1")


class ChatIn(BaseModel):
    message: str
    lang: str = "vi"
    user_id: int = 0
    user_name: str = ""
    history: list[dict[str, Any]] = Field(default_factory=list)
    model: str | None = None
    skill: str | None = None          # ép 1 skill cụ thể (nút Công cụ)
    use_memory: bool = True
    save_memory: bool = True
    # "private" = chat riêng (bật hedge cho nhanh) | "group"/"channel" = tuần tự
    chat_type: str = "private"


class MemIn(BaseModel):
    user_id: int
    text: str
    kind: str = "note"
    tags: str = ""


class MemQuery(BaseModel):
    user_id: int
    query: str
    limit: int = 8


def _auth(authorization: str | None) -> None:
    if TOKEN and authorization != f"Bearer {TOKEN}":
        raise HTTPException(status_code=401, detail="unauthorized")


async def _ollama(model: str, messages: list[dict[str, Any]]) -> dict:
    """Lấy message kế tiếp từ model.

    Brain tự quyết định đi cloud (router đa nhà) hay local (Ollama):
    - cloud: tool qua giao thức văn bản [TOOL: …], brain parse thành tool_calls
    - local: function calling gốc của Ollama
    Cả hai đều trả cùng một dạng {"role","content","tool_calls"?} nên vòng lặp
    tool bên dưới không phải sửa.
    """
    return await brain.complete(messages, model_hint=model, tool_specs=TOOL_SPECS)


def _ollama_stream(model: str, messages: list[dict[str, Any]], chat_type: str = "private"):
    """Trả về generator stream của Brain (chunk đúng format Ollama).

    Cố ý KHÔNG bọc thêm `async for ... yield`: chat_stream gọi
    `await stream.aclose()` để nhả kết nối, mà mỗi lớp generator lồng nhau là
    thêm một tầng GeneratorExit phải đi qua. Khi lớp trong đang chờ httpx đọc
    dở, aclose() sẽ treo ⇒ kết nối không được trả về pool ⇒ request sau chờ
    mãi. Trả thẳng generator thì chỉ còn đúng một tầng.

    chat_type quyết định hedge: "private" đua 2 nhà cho nhanh, "group"/"channel"
    đi tuần tự để khỏi tốn quota gấp đôi.
    """
    return brain.stream(
        messages, model_hint=model, tool_specs=TOOL_SPECS, chat_type=chat_type
    )


def _prepare(body: ChatIn) -> tuple[str, list[dict], list[dict[str, Any]], str, str]:
    """Dựng 4 vòng: Ring 0 (prompt) + Ring 1 (skill) + Ring 3 (memory) + khoá ngôn ngữ."""
    lang = body.lang if body.lang in ("vi", "en", "zh") else "vi"
    memory.current_user.set(body.user_id or 0)

    if body.skill:
        chosen = [s for s in skills.load_all() if s["name"] == body.skill]
    else:
        chosen = skills.pick(body.message)

    mem_block = memory.context_block(body.message, body.user_id) if body.use_memory and body.user_id else ""
    work = memory.work_block(body.user_id) if body.use_memory and body.user_id else ""
    system = build_system_prompt(
        lang=lang, skills=chosen, memory_block=mem_block, user_name=body.user_name, work_block=work
    )

    model = body.model or pick_model(body.message)
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": system},
        *body.history[-MAX_HISTORY:],
        {"role": "user", "content": body.message},
    ]
    return lang, chosen, messages, model, mem_block


def _log_turn(user_id: int, question: str, answer: str) -> None:
    """Lưu cả câu hỏi lẫn câu trả lời vào memory_log.

    Vì sao lưu cả câu trả lời: lớp recall (core/memory.py) đọc lại log này để
    "nhớ việc" qua nhiều phiên. Chỉ lưu câu hỏi thì model biết đã bàn gì nhưng
    không biết mình đã chốt/hứa gì. Cắt 300 ký tự cho nhẹ, không lưu file/thông
    tin nhạy cảm (log ở đây chỉ là snippet hội thoại).
    """
    if not user_id:
        return
    try:
        memory.log("chat", (question or "")[:300], user_id=user_id)
        if answer:
            memory.log("reply", answer[:300], user_id=user_id)
    except Exception:  # noqa: BLE001 — log không bao giờ được làm hỏng chat
        pass


def _nd(obj: dict[str, Any]) -> str:
    """1 dòng NDJSON cho stream."""
    return json.dumps(obj, ensure_ascii=False) + "\n"


@app.get("/health")
async def health() -> dict:
    """Health check: sống nếu ÍT NHẤT MỘT đường còn dùng được (local hoặc cloud).

    Vì sao không chỉ kiểm tra Ollama nữa: giờ đã có 5 nhà cloud. Ollama chết mà
    Groq sống thì bot vẫn trả lời được — báo ok:false lúc đó là báo sai, và
    systemd/monitor sẽ restart vô ích.
    """
    local_ok = False
    models: list[str] = []
    local_err: str | None = None
    try:
        async with httpx.AsyncClient(timeout=5) as c:
            r = await c.get(f"{OLLAMA}/api/tags")
            models = [m["name"] for m in r.json().get("models", [])]
        local_ok = True
    except Exception as e:  # noqa: BLE001
        local_err = str(e)

    b = brain.status()
    cloud_ok = bool(b.get("chain"))
    return {
        "ok": local_ok or cloud_ok,
        "version": "3.1",
        "local": {"ok": local_ok, "models": models, "error": local_err},
        "brain": b,
        # --- tương thích ngược (v2.x) ---
        # bot/main.py + vài script cũ đọc thẳng models/error ở cấp ngoài.
        # Giữ 2 khoá này để nâng cấp không làm vỡ chỗ đang chạy; đừng xoá
        # trước khi mọi consumer đã chuyển sang ["local"].
        "models": models,
        "error": local_err,
    }


@app.get("/brain/status")
async def brain_status(authorization: str | None = Header(default=None)) -> dict:
    """Chi tiết chuỗi provider đang xếp hạng + health từng nhà."""
    _auth(authorization)
    return {"ok": True, "brain": brain.status()}


@app.get("/telemetry/stats")
async def telemetry_stats(authorization: str | None = Header(default=None)) -> dict:
    """Bao nhiêu lượt đã ghi, bao nhiêu mẫu đủ chất lượng để train."""
    _auth(authorization)
    if telemetry is None:
        return {"ok": False, "error": "telemetry tắt"}
    return telemetry.stats()


@app.post("/telemetry/export")
async def telemetry_export(
    limit: int = 5000,
    authorization: str | None = Header(default=None),
) -> dict:
    """Xuất data/telemetry_gold.jsonl ({"messages":[...]}) để đưa vào SFT."""
    _auth(authorization)
    if telemetry is None:
        return {"ok": False, "error": "telemetry tắt"}
    return telemetry.export_sft(limit=limit)


@app.get("/skills")
async def list_skills() -> dict:
    return {
        "ok": True,
        "skills": [
            {
                "name": s["name"],
                "title": s["title"],
                "triggers": s["triggers"],
                "tools": s["tools"],
                "priority": s["priority"],
                "version": s["version"],
            }
            for s in skills.load_all(force=True)
        ],
    }


@app.post("/memory/add")
async def memory_add(body: MemIn, authorization: str | None = Header(default=None)) -> dict:
    _auth(authorization)
    return memory.add(body.text, kind=body.kind, tags=body.tags, user_id=body.user_id)


@app.post("/memory/search")
async def memory_search(body: MemQuery, authorization: str | None = Header(default=None)) -> dict:
    _auth(authorization)
    return memory.search(body.query, user_id=body.user_id, limit=body.limit)


@app.post("/chat")
async def chat(body: ChatIn, authorization: str | None = Header(default=None)) -> dict:
    _auth(authorization)

    lang, chosen, messages, model, mem_block = _prepare(body)
    trace: list[dict[str, Any]] = []

    for _ in range(MAX_ROUNDS):
        msg = await _ollama(model, messages)
        calls = msg.get("tool_calls") or []
        if not calls:
            answer = msg.get("content", "")
            if body.save_memory and body.user_id:
                _log_turn(body.user_id, body.message, answer)
            # ghi mẫu huấn luyện (đã che key/email/phone) — lỗi ghi không được làm hỏng chat
            if telemetry is not None:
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
            result = await call_tool(name, args)
            trace.append(
                {"tool": name, "args": args, "ok": result.get("ok"), "preview": str(result)[:240]}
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
    final = await _ollama(model, [messages[0], *messages[1:]])
    return {
        "answer": final.get("content", ""),
        "model": model,
        "lang": lang,
        "skills": skills.names(chosen),
        "trace": trace,
        "truncated": True,
    }


@app.post("/chat/stream")
async def chat_stream(body: ChatIn, authorization: str | None = Header(default=None)):
    """Như /chat nhưng nhả dần từng mẩu chữ (NDJSON) để bot hiện ngay, không bắt user đợi.

    Mỗi dòng là 1 JSON:
      {"type":"start","model":..,"lang":..,"skills":[..]}
      {"type":"delta","text":"..."}        # mẩu chữ mới
      {"type":"reset"}                     # model gọi tool → bỏ phần nháp đã hiện
      {"type":"tool","name":..,"ok":..}
      {"type":"done","answer":"...","model":..,"skills":[..],"trace":[..],"truncated":bool}
      {"type":"error","error":"...","partial":"..."}
    """
    _auth(authorization)
    lang, chosen, messages, model, _mem = _prepare(body)

    async def gen():
        t0 = time.monotonic()
        trace: list[dict[str, Any]] = []
        answer = ""
        emitted = False          # đã nhả chữ nào cho client chưa
        truncated = False
        rounds = 0
        forced = False

        yield _nd({"type": "start", "model": model, "lang": lang, "skills": skills.names(chosen)})

        try:
            while True:
                content = ""
                calls: list[dict[str, Any]] = []
                stream = _ollama_stream(model, messages, body.chat_type)
                try:
                    async for chunk in stream:
                        msg = chunk.get("message") or {}
                        piece = msg.get("content") or ""
                        if piece:
                            content += piece
                            answer += piece
                            emitted = True
                            yield _nd({"type": "delta", "text": piece})
                        if msg.get("tool_calls"):
                            calls.extend(msg["tool_calls"])
                        if chunk.get("done"):
                            break
                finally:
                    # Đóng generator = nhả kết nối về pool. Phải có trần thời gian:
                    # nếu generator đang kẹt trong httpx đọc dở, aclose() tạo ra một
                    # task athrow không bao giờ xong ⇒ kết nối treo ⇒ request sau
                    # của CÙNG process chờ mãi (đã tái hiện: test_streaming khựng
                    # ở mục 2). 2s là đủ cho đường lành, quá 2s thì bỏ luôn.
                    try:
                        await asyncio.wait_for(stream.aclose(), timeout=2.0)
                    except (asyncio.TimeoutError, asyncio.CancelledError, Exception):  # noqa: BLE001
                        pass

                if forced or not calls:
                    break

                # model gọi tool → phần chữ vừa nhả là nháp, bảo bot xoá rồi làm lại
                if emitted:
                    answer = ""
                    emitted = False
                    yield _nd({"type": "reset"})

                messages.append({"role": "assistant", "content": content, "tool_calls": calls})
                for tc in calls:
                    fn = tc.get("function", {}) or {}
                    name = fn.get("name", "")
                    args = fn.get("arguments") or {}
                    if isinstance(args, str):
                        try:
                            args = json.loads(args)
                        except json.JSONDecodeError:
                            args = {}
                    result = await call_tool(name, args)
                    trace.append(
                        {"tool": name, "args": args, "ok": result.get("ok"), "preview": str(result)[:240]}
                    )
                    yield _nd({"type": "tool", "name": name, "ok": bool(result.get("ok"))})
                    messages.append(
                        {
                            "role": "tool",
                            "name": name,
                            "content": json.dumps(result, ensure_ascii=False)[:20000],
                        }
                    )

                rounds += 1
                if rounds >= MAX_ROUNDS:
                    # chạm trần tool → buộc trả lời bằng dữ liệu đã có
                    messages.append(
                        {
                            "role": "user",
                            "content": "Đã chạm giới hạn công cụ. Hãy trả lời bằng những gì đã có, nêu rõ phần còn thiếu.",
                        }
                    )
                    truncated = True
                    forced = True

            if body.save_memory and body.user_id and answer:
                _log_turn(body.user_id, body.message, answer)

            if telemetry is not None and answer:
                telemetry.record(
                    user_text=body.message,
                    answer=answer,
                    lang=lang,
                    provider=brain.provider,
                    model=model,
                    ttft_ms=(time.monotonic() - t0) * 1000,
                    skills=skills.names(chosen),
                    tool_trace=trace,
                    system_prompt=messages[0].get("content", "") if messages else "",
                    user_id=body.user_id,
                )

            yield _nd(
                {
                    "type": "done",
                    "answer": answer,
                    "model": model,
                    "provider": brain.provider,
                    "lang": lang,
                    "skills": skills.names(chosen),
                    "trace": trace,
                    "truncated": truncated,
                    "elapsed": round(time.monotonic() - t0, 2),
                }
            )
        except Exception as e:  # noqa: BLE001 — stream chết giữa đường vẫn không được treo bot
            print(f"[chat/stream] lỗi: {e}")
            yield _nd({"type": "error", "error": str(e)[:300], "partial": answer})

    return StreamingResponse(
        gen(),
        media_type="application/x-ndjson",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
