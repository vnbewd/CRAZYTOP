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

app = FastAPI(title="CRAZYTOP Tier1", version="2.2")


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
        return {"ok": True, "models": models, "version": "2.2"}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": str(e), "version": "2.2"}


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
    if (body.message or "").strip().lower() in ("ping", "/ping", "ping!", "ping?"):
        pong_map = {
            "vi": "Pong! Bot đang hoạt động bình thường.",
            "en": "Pong! Bot is online and ready.",
            "zh": "Pong! 机器人在线并正常运行。",
        }
        return {
            "answer": pong_map.get(lang, pong_map["vi"]),
            "model": "instant",
            "lang": lang,
            "skills": [],
            "memory_used": False,
            "trace": [{"tool": "fast_ping", "ok": True}],
        }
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


# ================================================================ ẢNH & FILE
class VisionIn(BaseModel):
    path: str
    question: str = ""
    lang: str = "vi"
    user_id: int = 0
    user_name: str = ""


class LinkIn(BaseModel):
    text: str
    lang: str = "vi"
    user_id: int = 0
    user_name: str = ""
    question: str = ""


class FileIn(BaseModel):
    path: str
    question: str = ""
    lang: str = "vi"
    user_id: int = 0
    user_name: str = ""


FILE_CHUNK_CHARS = int(os.getenv("FILE_CHUNK_CHARS", "3500"))
FILE_MAX_CHUNKS = int(os.getenv("FILE_MAX_CHUNKS", "8"))
FILE_SUMMARY_CHARS = int(os.getenv("FILE_SUMMARY_MAX_CHARS", "6000"))
FILE_NUM_CTX = int(os.getenv("FILE_NUM_CTX", "8192"))

FILE_RULES = """## CHẾ ĐỘ ĐỌC FILE NGƯỜI DÙNG GỬI
Người dùng vừa gửi một file/ảnh và nội dung đã được trích ra bên dưới.
- Chỉ dựa vào nội dung trích xuất; KHÔNG bịa thêm chi tiết không có trong file.
- Nếu người dùng hỏi cụ thể thì trả lời đúng câu hỏi đó trước, chi tiết sau.
- Nếu người dùng không hỏi gì (chỉ gửi file) thì tóm tắt 5–8 gạch đầu dòng: file là gì,
  cấu trúc, nội dung chính, con số/tên riêng đáng chú ý.
- Khi trích nội dung từ nhiều file, ghi rõ tên file.
- Phần không đọc được (file nhị phân, PDF scan, file bị cắt) thì nói rõ là không đọc được,
  đừng đoán.
- Trả lời bằng ngôn ngữ của người dùng, giọng tự nhiên, không mở bài dài dòng.
"""

LINK_RULES = """## CHẾ ĐỘ ĐỌC LINK (GitHub / Google Drive)
Nội dung từ link người dùng dán đã được hệ thống ĐỌC SẴN và đưa vào phần NGUỒN bên dưới.
- Trả lời trực tiếp từ phần NGUỒN đó. KHÔNG gọi lại tool, KHÔNG xin thêm đường dẫn,
  KHÔNG bảo người dùng chạy lệnh gì trên máy họ.
- TUYỆT ĐỐI không bịa tên file, hàm, số dòng, nội dung không có trong NGUỒN.
- Nếu người dùng chỉ dán link mà không hỏi gì: nói repo/file đó là gì, cấu trúc thư mục
  (bullet), vài điểm đáng chú ý, và cách chạy/cài nếu đọc được từ README.
- Nếu người dùng hỏi cụ thể (repo làm gì, file này xử lý gì, sửa chỗ nào...): trả lời đúng
  câu hỏi trước, dẫn chứng bằng tên file trong NGUỒN, rồi mới tới chi tiết phụ.
- Nếu chỉ đọc được một phần: nói rõ đã đọc file nào, phần nào chưa đọc, đừng đoán.
- Nếu NGUỒN có mục LỖI: giải thích đúng lỗi đó bằng 1-2 câu và cách khắc phục ngắn gọn
  (ví dụ repo riêng cần GITHUB_TOKEN, hoặc file Drive cần share quyền), KHÔNG coi là đã đọc được.
- Trả lời bằng ngôn ngữ của người dùng, giọng tự nhiên, không mở bài dài dòng.
"""


async def _ollama_text(system: str, user: str) -> str:
    """Gọi model text (không tool) — dùng riêng cho việc đọc/tóm tắt file."""
    payload = {
        "model": pick_model(user),
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "stream": False,
        "keep_alive": KEEP_ALIVE,
        "options": {"num_ctx": FILE_NUM_CTX, "temperature": 0.2},
    }
    async with httpx.AsyncClient(timeout=600) as c:
        r = await c.post(f"{OLLAMA}/api/chat", json=payload)
        r.raise_for_status()
        return ((r.json().get("message") or {}).get("content") or "").strip()


def _split_chunks(text: str, size: int, limit: int) -> list[str]:
    """Cắt text theo ranh giới dòng, tối đa `limit` khối."""
    chunks: list[str] = []
    buf = ""
    for line in text.splitlines(keepends=True):
        if len(buf) + len(line) > size and buf:
            chunks.append(buf)
            buf = ""
        buf += line
        if len(chunks) >= limit:
            break
    if buf and len(chunks) < limit:
        chunks.append(buf)
    return chunks


async def _answer_about_file(
    text: str,
    question: str,
    lang: str,
    user_name: str,
    meta: str,
    entries: list[str] | None = None,
) -> str:
    lang_name = {"vi": "tiếng Việt", "en": "English", "zh": "中文"}.get(lang, "tiếng Việt")
    system = f"{build_system_prompt(lang=lang, user_name=user_name)}\n\n{FILE_RULES}"

    body = text or ""
    if len(body) > FILE_CHUNK_CHARS:
        # map: tóm tắt từng khối → reduce: trả lời trên bản tóm tắt
        chunks = _split_chunks(body, FILE_CHUNK_CHARS, FILE_MAX_CHUNKS)
        parts: list[str] = []
        for i, chunk in enumerate(chunks, 1):
            try:
                s = await _ollama_text(
                    f"Bạn đang đọc phần {i}/{len(chunks)} của một tài liệu. "
                    f"Tóm tắt trung thực, giữ số liệu/tên riêng/ý chính, tối đa 220 từ. "
                    f"Viết bằng {lang_name}.",
                    chunk,
                )
            except Exception:  # noqa: BLE001 — 1 khối lỗi không làm hỏng cả file
                s = chunk[:600]
            if s:
                parts.append(f"[phần {i}] {s}")
        body = "\n\n".join(parts)[:FILE_SUMMARY_CHARS]
        note = "\n(Tài liệu dài — nội dung dưới đây là bản tóm tắt từng phần.)"
    else:
        note = ""

    tree = ""
    if entries:
        tree = "\nDANH SÁCH FILE BÊN TRONG:\n" + "\n".join(f"- {e}" for e in entries[:120]) + "\n"

    prompt = (
        f"FILE NGƯỜI DÙNG GỬI: {meta}{tree}\n"
        f"NỘI DUNG ĐỌC ĐƯỢC:{note}\n{body or '(không trích được chữ nào từ file)'}\n\n"
        f"CÂU HỎI CỦA NGƯỜI DÙNG: "
        f"{question.strip() or 'File này có nội dung gì? Tóm tắt giúp mình.'}"
    )
    return await _ollama_text(system, prompt)


@app.get("/vision/status")
async def vision_status() -> dict:
    from app import vision as vision_mod

    return {"ok": True, **vision_mod.status()}


@app.post("/vision")
async def vision_endpoint(body: VisionIn, authorization: str | None = Header(default=None)) -> dict:
    """Nhìn 1 ảnh và trả lời câu hỏi về ảnh đó."""
    _auth(authorization)
    from app import vision as vision_mod
    from app.tools import _safe_path

    lang = body.lang if body.lang in ("vi", "en", "zh") else "vi"
    try:
        p = _safe_path(body.path)
    except PermissionError:
        return {"ok": False, "error": "path_not_allowed"}
    r = await vision_mod.see(p, question=body.question, lang=lang)
    if not r.get("ok"):
        return {"ok": False, "error": r.get("error") or "vision_unavailable"}
    if body.user_id:
        memory.log("vision", body.question[:200], user_id=body.user_id)
    return {"ok": True, "answer": r["text"], "model": r.get("model"), "lang": lang}


@app.post("/file")
async def file_endpoint(body: FileIn, authorization: str | None = Header(default=None)) -> dict:
    """Đọc file người dùng gửi: nén (zip/rar/7z/tar), docx/xlsx/pptx/pdf, text, ảnh."""
    _auth(authorization)
    from app import fileintel, vision as vision_mod
    from app.tools import _safe_path

    lang = body.lang if body.lang in ("vi", "en", "zh") else "vi"
    try:
        p = _safe_path(body.path)
    except PermissionError:
        return {"ok": False, "error": "path_not_allowed"}
    if not p.exists():
        return {"ok": False, "error": "file_not_found"}

    kind = fileintel.kind_of(p)
    if kind == "image":
        r = await vision_mod.see(p, question=body.question, lang=lang)
        if not r.get("ok"):
            return {"ok": False, "error": r.get("error") or "vision_unavailable"}
        return {"ok": True, "kind": "image", "answer": r["text"], "lang": lang}

    if kind == "archive":
        info = await asyncio.to_thread(fileintel.digest_archive, p)
    elif kind in ("text", "office", "pdf"):
        info = await asyncio.to_thread(fileintel.read_text_file, p)
    else:
        return {"ok": False, "error": "unsupported", "kind": kind,
                "name": p.name, "ext": p.suffix.lower()}

    if not info.get("ok"):
        return {"ok": False, "error": info.get("error") or "read_failed", "name": p.name}

    meta = fileintel.summarize_meta({**info, "name": p.name})
    try:
        answer = await _answer_about_file(
            info.get("text") or "",
            body.question,
            lang,
            body.user_name,
            meta,
            info.get("entries") or [],
        )
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": "model_unavailable", "detail": type(e).__name__}

    if body.user_id:
        memory.log("file", f"{p.name}: {body.question[:180]}", user_id=body.user_id)
    return {
        "ok": True,
        "kind": kind,
        "name": p.name,
        "answer": answer,
        "count": info.get("count"),
        "entries": (info.get("entries") or [])[:100],
        "files_read": info.get("files_read") or [],
        "chars": info.get("chars"),
        "truncated": bool(info.get("truncated")),
        "lang": lang,
    }

@app.get("/github/status")
async def github_status() -> dict:
    from app import github

    return github.status()


@app.get("/drive/status")
async def drive_status() -> dict:
    from app import gdrive

    return gdrive.status()


async def _answer_about_link(ctx: dict, question: str, lang: str, user_name: str,
                            captions: list[str]) -> str:
    lang_name = {"vi": "tiếng Việt", "en": "English", "zh": "中文"}.get(lang, "tiếng Việt")
    system = f"{build_system_prompt(lang=lang, user_name=user_name)}\n\n{LINK_RULES}"

    body = "\n\n".join(ctx.get("blocks") or [])
    if len(body) > FILE_CHUNK_CHARS * 2:
        body = body[: FILE_CHUNK_CHARS * 2] + "\n(còn nữa, đã cắt bớt)"

    if captions:
        body += "\n\nMÔ TẢ ẢNH ĐÍNH KÈM:\n" + "\n".join(captions)
    if ctx.get("errors"):
        body += "\n\nLỖI KHI ĐỌC LINK:\n" + "\n".join(ctx["errors"])

    prompt = (
        f"NGƯỜI DÙNG DÁN LINK VÀ HỎI:\n"
        f"{question.strip() or 'Link này có gì? Tóm tắt và giải thích giúp mình.'}\n\n"
        f"NGUỒN ĐÃ ĐỌC ĐƯỢC:\n{body or '(không đọc được nội dung nào)'}\n\n"
        f"Hãy trả lời bằng {lang_name}, bám sát NGUỒN, không bịa."
    )
    return await _ollama_text(system, prompt)


@app.post("/link")
async def link_endpoint(body: LinkIn, authorization: str | None = Header(default=None)) -> dict:
    """Người dùng dán link GitHub / Google Drive: đọc thật rồi trả lời."""
    _auth(authorization)
    from app import links as links_mod
    from app import vision as vision_mod

    lang = body.lang if body.lang in ("vi", "en", "zh") else "vi"
    ctx = await links_mod.build_context(body.text)
    if not ctx["blocks"] and not ctx["errors"]:
        return {"ok": False, "error": "no_link"}

    captions: list[str] = []
    for p in (ctx.get("images") or [])[:2]:
        try:
            v = await vision_mod.see(p, question=ctx.get("question") or body.question, lang=lang)
            captions.append(v["text"] if v.get("ok") else "(không xem được ảnh)")
        except Exception:  # noqa: BLE001 — ảnh lỗi không chặn phần còn lại
            captions.append("(không xem được ảnh)")

    try:
        answer = await _answer_about_link(ctx, body.question or ctx.get("question") or "",
                                          lang, body.user_name, captions)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": "model_unavailable", "detail": type(e).__name__}

    if body.user_id:
        memory.log("link", (body.text or "")[:180], user_id=body.user_id)
    return {
        "ok": True,
        "answer": answer,
        "lang": lang,
        "sources": ctx.get("sources") or [],
        "errors": ctx.get("errors") or [],
        "images": ctx.get("images") or [],
        "chars": sum(len(b) for b in ctx.get("blocks") or []),
    }
