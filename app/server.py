"""CRAZYTOP Tier 1 v3.3 — API server + vòng lặp tool + 4 vòng kiến trúc + always-on.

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

from app import cycle, pipeline, worker  # noqa: E402
from app.brain import brain  # noqa: E402
from app.routing import pick_model  # noqa: E402
from app.schemas import (  # noqa: E402
    ChatIn,
    EventIn,
    MemIn,
    MemQuery,
    OutboxIn,
    TimerIn,
)
from app.tools import TOOL_SPECS, call_tool  # noqa: E402
from core import agent, memory, skills  # noqa: E402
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

app = FastAPI(title="CRAZYTOP Tier1", version="3.4.0")


@app.on_event("startup")
async def _startup() -> None:
    """Bật vòng lặp always-on (hẹn giờ + sự kiện). Tắt bằng ALWAYS_ON=0."""
    worker.start()


@app.on_event("shutdown")
async def _shutdown() -> None:
    await worker.stop()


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
    """Dựng 4 vòng — uỷ quyền cho app/pipeline.py (1 não duy nhất cho mọi đường vào)."""
    return pipeline.build_messages(body)


def _log_turn(user_id: int, question: str, answer: str) -> None:
    """Ghi snippet hội thoại vào memory_log (xem app/pipeline.log_turn)."""
    pipeline.log_turn(user_id, question, answer)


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
        "version": "3.4.0",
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
    return await pipeline.run_turn(body)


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

# ================================================================ v3.3 always-on
# Hẹn giờ · hộp thư sự kiện · outbox · xuất file .txt
# Bot là "tay": nó gọi mấy route này để đặt việc và để lấy tin cần gửi.
# Tách khỏi bot giúp não không phụ thuộc vòng polling Telegram.

EXPORT_DIR = Path(os.getenv("EXPORT_DIR") or str(ROOT / "data" / "exports"))


@app.post("/agent/timers")
async def timer_create(body: TimerIn, authorization: str | None = Header(default=None)) -> dict:
    """Đặt 1 việc hẹn giờ (nhắc việc / gửi tin lúc khác / lặp lại)."""
    _auth(authorization)
    return agent.set_timer(
        body.user_id,
        body.chat_id,
        body.when,
        body.payload,
        kind=body.kind,
        repeat_secs=body.repeat_secs,
        lang=body.lang,
    )


@app.get("/agent/timers")
async def timer_index(
    user_id: int = 0,
    include_done: bool = False,
    authorization: str | None = Header(default=None),
) -> dict:
    _auth(authorization)
    rows = agent.list_timers(user_id, include_done=include_done)
    for r in rows:
        r["run_at_text"] = agent.fmt_ts(r.get("run_at"))
    return {"ok": True, "count": len(rows), "timers": rows}


@app.delete("/agent/timers")
async def timer_delete(
    user_id: int = 0, which: str = "all", authorization: str | None = Header(default=None)
) -> dict:
    _auth(authorization)
    return agent.cancel_timer(user_id, which)


@app.post("/agent/events")
async def event_push(body: EventIn, authorization: str | None = Header(default=None)) -> dict:
    """Bỏ 1 sự kiện vào hộp thư (webhook ngoài, cron, hệ thống khác)."""
    _auth(authorization)
    return agent.push_event(
        body.payload,
        source=body.source,
        etype=body.etype,
        dedupe_key=body.dedupe_key,
        user_id=body.user_id,
        chat_id=body.chat_id,
        lang=body.lang,
    )


@app.post("/agent/outbox")
async def outbox_add(body: OutboxIn, authorization: str | None = Header(default=None)) -> dict:
    _auth(authorization)
    return agent.enqueue(
        body.chat_id,
        body.text,
        kind=body.kind,
        file_name=body.file_name,
        caption=body.caption,
        user_id=body.user_id,
        reply_to=body.reply_to,
        origin=body.origin,
    )


@app.get("/agent/outbox")
async def outbox_pick(limit: int = 20, authorization: str | None = Header(default=None)) -> dict:
    """Bot lấy tin đang chờ để gửi (claim nguyên tử — 2 bot không gửi trùng)."""
    _auth(authorization)
    rows = agent.claim_outbox(limit)
    return {"ok": True, "count": len(rows), "items": rows}


@app.post("/agent/outbox/{outbox_id}/sent")
async def outbox_sent(outbox_id: int, authorization: str | None = Header(default=None)) -> dict:
    _auth(authorization)
    agent.outbox_sent(outbox_id)
    return {"ok": True}


@app.post("/agent/outbox/{outbox_id}/fail")
async def outbox_fail(
    outbox_id: int,
    error: str = "",
    authorization: str | None = Header(default=None),
) -> dict:
    _auth(authorization)
    return agent.outbox_fail(outbox_id, error)


@app.get("/agent/stats")
async def agent_stats(authorization: str | None = Header(default=None)) -> dict:
    """Số việc đang chờ/đang lỗi + nhịp tim của vòng quét (worker còn sống?)."""
    _auth(authorization)
    from app import worker

    return {"ok": True, **agent.stats(), "worker": worker.stats()}


@app.post("/cycle/run")
async def cycle_run(batch: int = 3, authorization: str | None = Header(default=None)) -> dict:
    """Chạy tay 1 nhịp (dùng cho cron/systemd timer nếu không muốn bật vòng lặp)."""
    _auth(authorization)
    return {"ok": True, **(await cycle.tick(batch=batch))}


@app.get("/mailhub/status")
async def mailhub_status_route(authorization: str | None = Header(default=None)) -> dict:
    """Trạng thái MailHub: version + thống kê + danh sách acc (đã che mật khẩu)."""
    _auth(authorization)
    from app import mailhub_bridge as mh

    try:
        return await mh.state_summary()
    except mh.MailHubError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.get("/mailhub/accounts")
async def mailhub_accounts_route(search: str = "", authorization: str | None = Header(default=None)) -> dict:
    _auth(authorization)
    from app import mailhub_bridge as mh

    try:
        accs = await mh.list_accounts(search=search)
    except mh.MailHubError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return {"ok": True, "count": len(accs), "accounts": accs}


@app.post("/mailhub/gmail")
async def mailhub_gmail_route(payload: dict, authorization: str | None = Header(default=None)) -> dict:
    """Mở Gmail trong profile của acc: {"account": "3" | "a@gmail.com"}."""
    _auth(authorization)
    from app import mailhub_bridge as mh

    try:
        return await mh.open_gmail(str(payload.get("account") or ""))
    except mh.MailHubError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.post("/mailhub/inbox")
async def mailhub_inbox_route(payload: dict, authorization: str | None = Header(default=None)) -> dict:
    _auth(authorization)
    from app import mailhub_bridge as mh

    try:
        return await mh.inbox(
            str(payload.get("account") or ""),
            limit=int(payload.get("limit") or 10),
            unread_only=bool(payload.get("unread_only")),
            search=str(payload.get("search") or ""),
        )
    except mh.MailHubError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.post("/mailhub/read")
async def mailhub_read_route(payload: dict, authorization: str | None = Header(default=None)) -> dict:
    _auth(authorization)
    from app import mailhub_bridge as mh

    try:
        return await mh.read_mail(
            str(payload.get("account") or ""),
            str(payload.get("uid") or ""),
            folder=str(payload.get("folder") or "INBOX"),
        )
    except mh.MailHubError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.post("/mailhub/fb")
async def mailhub_fb_route(payload: dict, authorization: str | None = Header(default=None)) -> dict:
    """Chạy Facebook tự động: {"kind": "like"|"friend", "accounts": ["3", ...], "limit": 10}."""
    _auth(authorization)
    from app import mailhub_bridge as mh

    refs = payload.get("accounts") or []
    if isinstance(refs, str):
        refs = [x.strip() for x in refs.replace(";", ",").split(",") if x.strip()]
    try:
        return await mh.fb_run(
            str(payload.get("kind") or "like"),
            list(refs),
            limit=payload.get("limit"),
            targets=payload.get("targets") if isinstance(payload.get("targets"), list) else None,
        )
    except mh.MailHubError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.get("/mailhub/fb/state")
async def mailhub_fb_state_route(job: str = "", authorization: str | None = Header(default=None)) -> dict:
    _auth(authorization)
    from app import mailhub_bridge as mh

    try:
        return await mh.fb_state(job)
    except mh.MailHubError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.post("/mailhub/fb/stop")
async def mailhub_fb_stop_route(payload: dict, authorization: str | None = Header(default=None)) -> dict:
    _auth(authorization)
    from app import mailhub_bridge as mh

    try:
        return await mh.fb_stop(str(payload.get("job") or ""))
    except mh.MailHubError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.get("/mailhub/totp")
async def mailhub_totp_route(account: str = "", authorization: str | None = Header(default=None)) -> dict:
    _auth(authorization)
    from app import mailhub_bridge as mh

    try:
        return await mh.get_totp(account)
    except mh.MailHubError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.post("/export/text")
async def export_text_route(payload: dict, authorization: str | None = Header(default=None)) -> dict:
    """Chuẩn hoá nội dung rồi ghi ra .txt — KHÔNG để model tự "tạo file".

    body: {"text": "...", "name": "ten-file", "lang": "vi"}
    trả : {"ok": true, "path": "...", "filename": "...", "bytes": 123}
    """
    _auth(authorization)
    from app import exporter

    text = str(payload.get("text") or "")
    if not text.strip():
        raise HTTPException(status_code=400, detail="text rỗng")
    name = str(payload.get("name") or "") or exporter.filename_from_request(text)
    # "request" là câu người dùng đã hỏi (nếu có). Đừng truyền chính nội dung làm
    # yêu cầu: bộ lọc echo sẽ tưởng model chép lời người dùng và viết lại từ đầu.
    question = str(payload.get("request") or "")
    path, cleaned, _retried = await exporter.export_text(
        question, text, lang=str(payload.get("lang") or "vi"), name_hint=name, out_dir=EXPORT_DIR
    )
    return {
        "ok": True,
        "path": str(path),
        "filename": path.name,
        "bytes": path.stat().st_size,
        "chars": len(cleaned),
    }
