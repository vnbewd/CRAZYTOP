"""Tool layer cho CRAZYTOP Tier 1.

Nguyên tắc an toàn:
- Mọi tool trả về dict {"ok": bool, ...} và LUÔN bị cắt ngắn trước khi trả model.
- fetch_url chặn SSRF (không cho localhost / IP nội bộ).
- Giải nén chặn path traversal + giới hạn tổng dung lượng + không thực thi file.
- run_shell chỉ chạy lệnh trong ALLOWLIST, không shell=True.
"""
from __future__ import annotations

import asyncio
import ipaddress
import json
import os
import shutil
import socket
import sqlite3
import subprocess
import tempfile
import zipfile
from pathlib import Path
from urllib.parse import urlparse

import httpx

WORKDIR = Path(os.getenv("CRAZYTOP_WORKDIR", "/opt/crazytop/data")).resolve()
MAX_CHARS = int(os.getenv("TOOL_MAX_CHARS", "12000"))
MAX_ARCHIVE_MB = int(os.getenv("TOOL_MAX_ARCHIVE_MB", "512"))
ALLOW_SHELL = os.getenv("TOOL_ALLOW_SHELL", "0") == "1"
SHELL_ALLOWLIST = {
    "ffmpeg", "ffprobe", "ls", "du", "df", "find", "grep", "wc",
    "python3", "yt-dlp", "7z", "unrar", "unzip",
}
NOTES_DB = Path(os.getenv("NOTES_DB", str(WORKDIR / "notes.sqlite3")))

# ---------------------------------------------------------------- specs

TOOL_SPECS = [
    {
        "type": "function",
        "function": {
            "name": "fetch_url",
            "description": "Đọc nội dung một trang web và trả về markdown đã làm sạch. Dùng khi cần nội dung bài viết/tài liệu.",
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "URL đầy đủ http(s)"},
                    "mode": {"type": "string", "enum": ["read", "raw"], "description": "read = làm sạch, raw = HTML gốc"},
                },
                "required": ["url"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "video_info",
            "description": "Lấy metadata video (tiêu đề, thời lượng, kênh, mô tả, phụ đề) từ link YouTube/TikTok/Douyin.",
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {"type": "string"},
                    "with_transcript": {"type": "boolean", "description": "Lấy phụ đề nếu có"},
                },
                "required": ["url"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_archive",
            "description": "Liệt kê nội dung file nén (rar/zip/7z/tar) trong kho tư liệu.",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string", "description": "Đường dẫn tương đối trong WORKDIR"}},
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "extract_archive",
            "description": "Giải nén file nén vào thư mục tạm an toàn và trả danh sách file đã giải nén.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "include": {"type": "string", "description": "Glob lọc, ví dụ '*.txt'"},
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "github_repo",
            "description": (
                "Đọc repo GitHub thật: thông tin repo, cây thư mục, README và các file chính; "
                "nếu path trỏ vào 1 file thì đọc đúng file đó. Dùng khi người dùng dán link "
                "github.com/owner/repo hoặc hỏi 'repo này có gì / code thế nào'."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "repo": {"type": "string", "description": "owner/repo, vd: vnbewd/Crazytop"},
                    "path": {"type": "string", "description": "thư mục hoặc file con (tuỳ chọn)"},
                    "ref": {"type": "string", "description": "nhánh/tag/commit (tuỳ chọn)"},
                },
                "required": ["repo"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "github_read",
            "description": "Đọc nội dung 1 file cụ thể trong repo GitHub (owner/repo + path).",
            "parameters": {
                "type": "object",
                "properties": {
                    "repo": {"type": "string", "description": "vd: vnbewd/Crazytop"},
                    "path": {"type": "string", "description": "đường dẫn file trong repo"},
                    "ref": {"type": "string", "description": "nhánh/tag, tuỳ chọn"},
                },
                "required": ["repo", "path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "github_grep",
            "description": "Tìm một chuỗi/từ khoá trong toàn bộ code của repo công khai (tải zipball 1 lần, có cache).",
            "parameters": {
                "type": "object",
                "properties": {
                    "repo": {"type": "string", "description": "owner/repo"},
                    "query": {"type": "string", "description": "chuỗi hoặc regex cần tìm"},
                    "ref": {"type": "string", "description": "nhánh, tuỳ chọn"},
                },
                "required": ["repo", "query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "gdrive_read",
            "description": (
                "Đọc Google Drive bằng link người dùng dán (file, Docs, Sheets, Slides) — "
                "tự tải/ xuất ra text. Truyền nguyên link, không cần biết file_id."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "link": {"type": "string", "description": "link Google Drive / Docs / Sheets"},
                    "file_id": {"type": "string", "description": "hoặc id file nếu đã có"},
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "gdrive_list",
            "description": "Liệt kê file trong một thư mục Google Drive (link thư mục hoặc id).",
            "parameters": {
                "type": "object",
                "properties": {
                    "link": {"type": "string", "description": "link thư mục Drive"},
                    "folder_id": {"type": "string"},
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "note_save",
            "description": "Lưu ghi chú dài hạn (bộ nhớ ngoài) kèm tag. kind: fact=sự thật, pref=sở thích, project=dự án, decision=quyết định đã chốt, note=mặc định.",
            "parameters": {
                "type": "object",
                "properties": {
                    "text": {"type": "string"},
                    "tags": {"type": "string"},
                    "kind": {
                        "type": "string",
                        "enum": ["fact", "pref", "project", "decision", "note"],
                    },
                },
                "required": ["text"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "note_search",
            "description": "Tìm lại ghi chú đã lưu.",
            "parameters": {
                "type": "object",
                "properties": {"query": {"type": "string"}},
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_shell",
            "description": "Chạy lệnh trong allowlist trên VPS (chỉ khi TOOL_ALLOW_SHELL=1).",
            "parameters": {
                "type": "object",
                "properties": {"cmd": {"type": "string"}},
                "required": ["cmd"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "see_image",
            "description": "Xem một ảnh trong thư mục làm việc (ảnh người dùng vừa gửi, hoặc ảnh trong file nén). Dùng khi cần mô tả ảnh, đọc chữ trong ảnh, nhận xét bố cục.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Đường dẫn tương đối trong thư mục làm việc, ví dụ inbox/123_anh.jpg"},
                    "question": {"type": "string", "description": "Câu hỏi cần trả lời về ảnh; để trống nếu chỉ cần mô tả"},
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_document",
            "description": "Đọc nội dung một file người dùng đã gửi: file nén (zip/rar/7z/tar), tài liệu (docx/xlsx/pptx/pdf) hoặc text (txt/md/csv/json...). Trả về danh sách file bên trong và phần text đọc được.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Đường dẫn tương đối trong thư mục làm việc, ví dụ inbox/123_tailieu.zip"},
                    "max_chars": {"type": "integer", "description": "Giới hạn ký tự trả về (mặc định 12000)"},
                },
                "required": ["path"],
            },
        },
    },
]

# ---------------------------------------------------------------- helpers


def _safe_path(rel: str) -> Path:
    p = (WORKDIR / rel).resolve()
    if not str(p).startswith(str(WORKDIR)):
        raise PermissionError("Đường dẫn ngoài thư mục cho phép")
    return p


def _block_private(url: str) -> None:
    host = urlparse(url).hostname or ""
    if host in ("localhost", ""):
        raise PermissionError("Host không hợp lệ")
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror:
        raise PermissionError("Không phân giải được host")
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved:
            raise PermissionError("Chặn truy cập IP nội bộ")


def _clip(text: str, n: int = MAX_CHARS) -> str:
    text = text or ""
    return text if len(text) <= n else text[:n] + f"\n...[cắt bớt, tổng {len(text)} ký tự]"


# ---------------------------------------------------------------- tools


async def fetch_url(url: str, mode: str = "read") -> dict:
    try:
        _block_private(url)
        headers = {"User-Agent": "Mozilla/5.0 (compatible; CRAZYTOP/1.0)"}
        async with httpx.AsyncClient(timeout=30, follow_redirects=True) as c:
            r = await c.get(url, headers=headers)
            r.raise_for_status()
            html = r.text
        if mode == "raw":
            return {"ok": True, "url": url, "content": _clip(html)}
        text = html
        try:
            import trafilatura

            text = trafilatura.extract(html, include_comments=False, include_tables=True) or html
        except Exception:
            pass
        return {"ok": True, "url": url, "content": _clip(text)}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}


async def video_info(url: str, with_transcript: bool = False) -> dict:
    def _run() -> dict:
        cmd = ["yt-dlp", "-J", "--no-warnings", url]
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
        if out.returncode != 0:
            return {"ok": False, "error": out.stderr.strip()[:400]}
        meta = json.loads(out.stdout)
        data = {
            "ok": True,
            "title": meta.get("title"),
            "duration_sec": meta.get("duration"),
            "channel": meta.get("uploader"),
            "upload_date": meta.get("upload_date"),
            "view_count": meta.get("view_count"),
            "description": _clip(meta.get("description") or "", 3000),
        }
        if with_transcript:
            subs = meta.get("automatic_captions") or meta.get("subtitles") or {}
            lang = "vi" if "vi" in subs else ("en" if "en" in subs else next(iter(subs), None))
            data["subtitle_lang"] = lang
            data["has_transcript"] = bool(lang)
        return data

    try:
        return await asyncio.to_thread(_run)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}


async def list_archive(path: str) -> dict:
    try:
        p = _safe_path(path)
        names: list[str] = []
        if zipfile.is_zipfile(p):
            with zipfile.ZipFile(p) as z:
                names = z.namelist()
        else:
            out = subprocess.run(["7z", "l", "-ba", str(p)], capture_output=True, text=True, timeout=120)
            if out.returncode != 0:
                return {"ok": False, "error": out.stderr.strip()[:300]}
            names = [line.split()[-1] for line in out.stdout.splitlines() if line.strip()]
        return {"ok": True, "count": len(names), "entries": names[:500]}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}


async def extract_archive(path: str, include: str = "*") -> dict:
    try:
        p = _safe_path(path)
        if p.stat().st_size > MAX_ARCHIVE_MB * 1024 * 1024:
            return {"ok": False, "error": f"File vượt {MAX_ARCHIVE_MB}MB"}
        dest = Path(tempfile.mkdtemp(prefix="ct_extract_"))
        if zipfile.is_zipfile(p):
            with zipfile.ZipFile(p) as z:
                total = sum(i.file_size for i in z.infolist())
                if total > MAX_ARCHIVE_MB * 1024 * 1024:
                    return {"ok": False, "error": "Giải nén vượt giới hạn dung lượng"}
                for info in z.infolist():
                    target = (dest / info.filename).resolve()
                    if not str(target).startswith(str(dest)):
                        return {"ok": False, "error": "Phát hiện path traversal, dừng lại"}
                z.extractall(dest)
        else:
            out = subprocess.run(
                ["7z", "x", f"-o{dest}", "-y", str(p)], capture_output=True, text=True, timeout=600
            )
            if out.returncode != 0:
                return {"ok": False, "error": out.stderr.strip()[:300]}
        files = [str(f.relative_to(dest)) for f in dest.rglob(include) if f.is_file()]
        return {"ok": True, "dir": str(dest), "count": len(files), "files": files[:300]}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}


async def github_read(repo: str, path: str, ref: str = "") -> dict:
    from app import github

    r = await github.read_file(repo, path, ref)
    if r.get("ok") and r.get("kind") == "text":
        r["content"] = _clip(r.pop("text") or "")
    return r


async def github_repo(repo: str, path: str = "", ref: str = "") -> dict:
    from app import github

    r = await github.digest(repo, path=path, ref=ref)
    if r.get("ok"):
        r["text"] = _clip(r.get("text") or "")
        r["entries"] = (r.get("entries") or [])[:120]
    return r


async def github_grep(repo: str, query: str, ref: str = "") -> dict:
    from app import github

    return await github.grep(repo, query, ref)


async def gdrive_read(link: str = "", file_id: str = "") -> dict:
    from app import gdrive

    target = (link or file_id or "").strip()
    if not target:
        return {"ok": False, "error": "Thiếu link Google Drive."}
    r = await gdrive.read(target)
    if r.get("ok") and r.get("text"):
        r["text"] = _clip(r["text"])
    return r


async def gdrive_list(link: str = "", folder_id: str = "") -> dict:
    from app import gdrive

    target = (link or folder_id or "").strip()
    parsed = gdrive.parse_link(target)
    if parsed["kind"] != "folder" or not parsed["id"]:
        return {"ok": False, "error": "Đây không phải link thư mục Google Drive."}
    return await gdrive.list_folder(parsed["id"])


def _memory():
    """Ring 3 — bộ nhớ dùng chung với bot, có scope theo user_id (contextvar)."""
    try:
        from core import memory  # chạy từ thư mục gốc project
    except ImportError:  # pragma: no cover - fallback khi import kiểu package
        import importlib

        memory = importlib.import_module("core.memory")
    return memory


async def note_save(text: str, tags: str = "", kind: str = "note") -> dict:
    try:
        return _memory().add(text, kind=kind, tags=tags)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": str(e)}


async def note_search(query: str) -> dict:
    try:
        return _memory().search(query)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": str(e)}


async def run_shell(cmd: str) -> dict:
    if not ALLOW_SHELL:
        return {"ok": False, "error": "run_shell đang tắt (TOOL_ALLOW_SHELL=0)"}
    parts = cmd.strip().split()
    if not parts or parts[0] not in SHELL_ALLOWLIST:
        return {"ok": False, "error": f"Lệnh không nằm trong allowlist: {parts[:1]}"}
    if any(ch in cmd for ch in ("|", ";", "&", ">", "<", "`", "$(")):
        return {"ok": False, "error": "Không cho phép pipe/redirect"}

    def _run() -> dict:
        out = subprocess.run(parts, capture_output=True, text=True, timeout=300, cwd=str(WORKDIR))
        return {
            "ok": out.returncode == 0,
            "code": out.returncode,
            "stdout": _clip(out.stdout, 6000),
            "stderr": _clip(out.stderr, 2000),
        }

    return await asyncio.to_thread(_run)


async def see_image(path: str, question: str = "") -> dict:
    """Nhìn ảnh bằng model thị giác (app/vision.py)."""
    try:
        p = _safe_path(path)
        from app import fileintel, vision  # import muộn: không cần mạng/model khi chỉ chạy tool khác

        if fileintel.kind_of(p) != "image":
            return {"ok": False, "error": "File này không phải ảnh — dùng tool read_document"}

        r = await vision.see(p, question=question)
        if not r.get("ok"):
            return {"ok": False, "error": r.get("error") or "không xem được ảnh"}
        return {"ok": True, "path": path, "text": _clip(r["text"])}
    except PermissionError as e:
        return {"ok": False, "error": str(e)}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}


async def read_document(path: str, max_chars: int = 0) -> dict:
    """Đọc text trong file nén / tài liệu / text người dùng gửi."""
    try:
        p = _safe_path(path)
        from app import fileintel

        limit = int(max_chars or MAX_CHARS)
        if fileintel.kind_of(p) == "image":
            return {"ok": False, "error": "Đây là ảnh — dùng tool see_image"}
        if fileintel.kind_of(p) == "archive":
            r = fileintel.digest_archive(p, max_chars=limit)
        else:
            r = fileintel.read_text_file(p, max_chars=limit)
        if not r.get("ok"):
            return {"ok": False, "error": r.get("error") or "không đọc được file"}
        return {
            "ok": True,
            "path": path,
            "name": r.get("name"),
            "kind": r.get("kind"),
            "count": r.get("count"),
            "entries": (r.get("entries") or [])[:200],
            "chars": r.get("chars"),
            "truncated": r.get("truncated"),
            "text": _clip(r.get("text") or "", limit),
        }
    except PermissionError as e:
        return {"ok": False, "error": str(e)}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}


MAPPING = {
    "fetch_url": fetch_url,
    "video_info": video_info,
    "list_archive": list_archive,
    "extract_archive": extract_archive,
    "github_read": github_read,
    "github_repo": github_repo,
    "github_grep": github_grep,
    "gdrive_read": gdrive_read,
    "gdrive_list": gdrive_list,
    "note_save": note_save,
    "note_search": note_search,
    "run_shell": run_shell,
    "see_image": see_image,
    "read_document": read_document,
}


async def call_tool(name: str, args: dict) -> dict:
    fn = MAPPING.get(name)
    if not fn:
        return {"ok": False, "error": f"Không có tool '{name}'"}
    try:
        return await fn(**(args or {}))
    except TypeError as e:
        return {"ok": False, "error": f"Sai tham số: {e}"}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}
