"""CRAZYTOP Tier 1 v2.1 — API server + vòng lặp tool + 4 vòng kiến trúc.

Luồng 1 request /chat:
    Ring 0 (core prompt)  +  Ring 1 (skill chọn theo câu hỏi)
  + Ring 3 (memory liên quan)  +  khoá ngôn ngữ UI
  → Ollama (3b hoặc 7b) → nếu có tool_calls → Ring 2 tools → lặp ≤ 6 lượt → trả answer

Chạy: uvicorn app.server:app --host 127.0.0.1 --port 8100
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel, Field

# cho phép import "core.*" dù chạy bằng uvicorn từ thư mục project
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.routing import pick_model  # noqa: E402
from app.tools import TOOL_SPECS, call_tool  # noqa: E402
from core import memory, skills  # noqa: E402
from core.prompt import build_system_prompt  # noqa: E402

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
    payload = {
        "model": model,
        "messages": messages,
        "stream": False,
        "tools": TOOL_SPECS,
        "keep_alive": KEEP_ALIVE,
        "options": {"num_ctx": NUM_CTX, "temperature": TEMPERATURE},
    }
    async with httpx.AsyncClient(timeout=300) as c:
        r = await c.post(f"{OLLAMA}/api/chat", json=payload)
        r.raise_for_status()
        return r.json()["message"]


@app.get("/health")
async def health() -> dict:
    try:
        async with httpx.AsyncClient(timeout=5) as c:
            r = await c.get(f"{OLLAMA}/api/tags")
            models = [m["name"] for m in r.json().get("models", [])]
        return {"ok": True, "models": models, "version": "2.1"}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": str(e), "version": "2.1"}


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

    lang = body.lang if body.lang in ("vi", "en", "zh") else "vi"
    # mọi tool note_save/note_search trong lượt này ghi đúng user
    memory.current_user.set(body.user_id or 0)

    if body.skill:
        chosen = [s for s in skills.load_all() if s["name"] == body.skill]
    else:
        chosen = skills.pick(body.message)

    mem_block = memory.context_block(body.message, body.user_id) if body.use_memory and body.user_id else ""
    system = build_system_prompt(
        lang=lang, skills=chosen, memory_block=mem_block, user_name=body.user_name
    )

    model = body.model or pick_model(body.message)
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": system},
        *body.history[-MAX_HISTORY:],
        {"role": "user", "content": body.message},
    ]
    trace: list[dict[str, Any]] = []

    for _ in range(MAX_ROUNDS):
        msg = await _ollama(model, messages)
        calls = msg.get("tool_calls") or []
        if not calls:
            answer = msg.get("content", "")
            if body.save_memory and body.user_id:
                memory.log("chat", body.message[:200], user_id=body.user_id)
            return {
                "answer": answer,
                "model": model,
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
