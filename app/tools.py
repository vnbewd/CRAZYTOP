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
import socket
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
GH_TOKEN = os.getenv("GITHUB_TOKEN", "")
GD_CRED = os.getenv("GDRIVE_SA_JSON", "")
# "NOTES_DB=" rỗng trong .env = chưa đặt → dùng mặc định trong WORKDIR
NOTES_DB = Path(os.getenv("NOTES_DB") or str(WORKDIR / "notes.sqlite3"))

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
            "description": "Xem thông tin, cây thư mục và nội dung tổng quan của một repository GitHub (dùng owner/repo hoặc link repo).",
            "parameters": {
                "type": "object",
                "properties": {
                    "repo": {"type": "string", "description": "Tên repo dạng owner/repo hoặc URL GitHub."},
                    "path": {"type": "string", "description": "Đường dẫn thư mục con tùy chọn trong repo."},
                },
                "required": ["repo"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "github_read",
            "description": "Đọc một file trong repo GitHub (owner/repo + path).",
            "parameters": {
                "type": "object",
                "properties": {
                    "repo": {"type": "string", "description": "vd: luka0x12/Lyra"},
                    "path": {"type": "string"},
                    "ref": {"type": "string", "description": "nhánh/tag, mặc định main"},
                },
                "required": ["repo", "path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "github_grep",
            "description": "Tìm kiếm chuỗi/mã nguồn bên trong một repository GitHub.",
            "parameters": {
                "type": "object",
                "properties": {
                    "repo": {"type": "string", "description": "Tên repo dạng owner/repo hoặc URL GitHub."},
                    "query": {"type": "string", "description": "Từ khóa cần tìm."},
                    "path": {"type": "string", "description": "Đường dẫn thư mục con tùy chọn."},
                },
                "required": ["repo", "query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "gdrive_read",
            "description": "Đọc nội dung một file Google Drive theo file_id (Docs/Sheets xuất ra text).",
            "parameters": {
                "type": "object",
                "properties": {"file_id": {"type": "string"}},
                "required": ["file_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "gdrive_list",
            "description": "Liệt kê danh sách file và thư mục con bên trong một thư mục Google Drive.",
            "parameters": {
                "type": "object",
                "properties": {
                    "link": {"type": "string", "description": "Link hoặc ID thư mục Google Drive."},
                },
                "required": ["link"],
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
            "name": "task_save",
            "description": "Ghi/cập nhật một VIỆC ĐANG LÀM của người dùng (worklog) để các lượt sau và các phiên sau vẫn nhớ. Dùng khi người dùng giao việc nhiều bước, hoặc chốt một hướng làm.",
            "parameters": {
                "type": "object",
                "properties": {
                    "title": {"type": "string", "description": "Một dòng ngắn, rõ: đang làm gì"},
                    "detail": {"type": "string", "description": "Chi tiết/tiến độ, tuỳ chọn"},
                    "status": {
                        "type": "string",
                        "enum": ["open", "doing", "waiting", "done", "dropped"],
                    },
                },
                "required": ["title"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "task_list",
            "description": "Xem danh sách việc đang dở của người dùng này (kèm trạng thái và lần cập nhật cuối).",
            "parameters": {
                "type": "object",
                "properties": {
                    "include_done": {"type": "boolean", "description": "Có lấy cả việc đã xong không"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "task_done",
            "description": "Đánh dấu một việc đã xong (theo id hoặc theo tiêu đề gần đúng).",
            "parameters": {
                "type": "object",
                "properties": {"id_or_title": {"type": "string"}},
                "required": ["id_or_title"],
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
            "name": "timer_set",
            "description": (
                "Đặt một việc HẸN GIỜ cho chính người dùng này: nhắc việc, hoặc một câu "
                "cần gửi vào lúc khác (kể cả lặp lại hằng ngày/hằng tuần). "
                "Dùng khi người dùng nói 'nhắc mình lúc 20h', 'mai 8h gửi mình tổng kết', "
                "'mỗi sáng 7h nhắc ...'. 'when' nhận: 'in 30m', 'sau 2 giờ', '20:30', "
                "'2026-12-21 08:00', '21/12/2026 07:30'. 'text' là NỘI DUNG sẽ gửi cho "
                "người dùng lúc đó — viết đủ ý, đừng viết tắt."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "when": {"type": "string", "description": "Thời điểm: '20:30', 'in 2h', '21/12/2026 07:30'"},
                    "text": {"type": "string", "description": "Nội dung gửi cho người dùng lúc đó"},
                    "repeat_secs": {
                        "type": "integer",
                        "description": "0 = chỉ 1 lần. Lặp lại: 86400 = mỗi ngày, 604800 = mỗi tuần, 3600 = mỗi giờ",
                    },
                },
                "required": ["when", "text"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "timer_list",
            "description": "Xem các việc hẹn giờ đang chờ của người dùng này (kèm thời điểm và lặp lại).",
            "parameters": {
                "type": "object",
                "properties": {
                    "include_done": {"type": "boolean", "description": "Có lấy cả việc đã xong/đã huỷ không"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "timer_cancel",
            "description": "Huỷ việc hẹn giờ. which='all' để huỷ hết, hoặc truyền id cụ thể.",
            "parameters": {
                "type": "object",
                "properties": {
                    "which": {"type": "string", "description": "'all' hoặc id của việc cần huỷ"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "mailhub_status",
            "description": (
                "Xem trạng thái MailHub: số acc, thống kê trạng thái, danh sách acc "
                "(id, email, nhóm, trạng thái). Dùng khi người dùng hỏi về kho acc Gmail trong MailHub."
            ),
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "mailhub_gmail",
            "description": (
                "Mở Gmail trong profile của một acc MailHub (trình duyệt thật, đúng proxy + vân tay). "
                "Dùng khi người dùng muốn mở/đăng nhập Gmail của acc."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "account": {"type": "string", "description": "id hoặc email của acc trong MailHub"},
                },
                "required": ["account"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "mailhub_inbox",
            "description": "Xem danh sách thư mới nhất trong hộp thư Gmail của một acc MailHub (uid, người gửi, tiêu đề, ngày).",
            "parameters": {
                "type": "object",
                "properties": {
                    "account": {"type": "string", "description": "id hoặc email của acc"},
                    "limit": {"type": "integer", "description": "số thư tối đa (mặc định 10, tối đa 50)"},
                    "unread_only": {"type": "boolean", "description": "chỉ thư chưa đọc"},
                    "search": {"type": "string", "description": "tìm theo người gửi/tiêu đề"},
                },
                "required": ["account"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "mailhub_read",
            "description": "Đọc nội dung đầy đủ một thư Gmail theo uid (lấy uid từ mailhub_inbox).",
            "parameters": {
                "type": "object",
                "properties": {
                    "account": {"type": "string", "description": "id hoặc email của acc"},
                    "uid": {"type": "string", "description": "uid của thư"},
                    "folder": {"type": "string", "description": "mặc định INBOX"},
                },
                "required": ["account", "uid"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "mailhub_fb",
            "description": (
                "Chạy Facebook tự động trong MailHub: 'like' = tự thích bài trên newsfeed, "
                "'friend' = tự gửi lời mời kết bạn. Dùng khi người dùng muốn autolike / auto kết bạn."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "kind": {"type": "string", "enum": ["like", "friend"]},
                    "accounts": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "danh sách id hoặc email acc",
                    },
                    "limit": {"type": "integer", "description": "số thao tác tối đa mỗi acc (tùy chọn)"},
                    "targets": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "link/trang đích tùy chọn cho autolike",
                    },
                },
                "required": ["kind", "accounts"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "mailhub_totp",
            "description": "Lấy mã 2FA hiện tại của một acc MailHub.",
            "parameters": {
                "type": "object",
                "properties": {"account": {"type": "string"}},
                "required": ["account"],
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


def _github_mod():
    try:
        from app import github as gh_mod
    except ImportError:
        import importlib
        gh_mod = importlib.import_module("app.github")
    return gh_mod


def _gdrive_mod():
    try:
        from app import gdrive as gd_mod
    except ImportError:
        import importlib
        gd_mod = importlib.import_module("app.gdrive")
    return gd_mod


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


async def github_repo(repo: str, path: str = "") -> dict:
    gh = _github_mod()
    for fn_name in ("repo_digest", "get_repo_digest", "repo_info"):
        fn = getattr(gh, fn_name, None)
        if callable(fn):
            res = fn(repo, path=path) if fn_name == "repo_digest" else fn(repo)
            return await res if asyncio.iscoroutine(res) else res
    return {"ok": False, "error": "app.github chưa có hàm repo_digest"}


async def github_read(repo: str, path: str, ref: str = "main") -> dict:
    try:
        headers = {"Accept": "application/vnd.github.raw+json"}
        if GH_TOKEN:
            headers["Authorization"] = f"Bearer {GH_TOKEN}"
        url = f"https://api.github.com/repos/{repo}/contents/{path}?ref={ref}"
        async with httpx.AsyncClient(timeout=30) as c:
            r = await c.get(url, headers=headers)
            r.raise_for_status()
            return {"ok": True, "repo": repo, "path": path, "content": _clip(r.text)}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}


async def github_grep(repo: str, query: str, path: str = "") -> dict:
    gh = _github_mod()
    for fn_name in ("grep_repo", "repo_grep", "search_repo"):
        fn = getattr(gh, fn_name, None)
        if callable(fn):
            res = fn(repo, query, path=path) if path else fn(repo, query)
            return await res if asyncio.iscoroutine(res) else res
    return {"ok": False, "error": "app.github chưa có hàm grep_repo"}


async def gdrive_read(file_id: str) -> dict:
    if not GD_CRED:
        return {"ok": False, "error": "Chưa cấu hình GDRIVE_SA_JSON"}

    def _run() -> dict:
        from google.oauth2 import service_account  # type: ignore
        from googleapiclient.discovery import build  # type: ignore

        creds = service_account.Credentials.from_service_account_file(
            GD_CRED, scopes=["https://www.googleapis.com/auth/drive.readonly"]
        )
        svc = build("drive", "v3", credentials=creds, cache_discovery=False)
        meta = svc.files().get(fileId=file_id, fields="name,mimeType").execute()
        mime = meta["mimeType"]
        if mime.startswith("application/vnd.google-apps"):
            data = svc.files().export(fileId=file_id, mimeType="text/plain").execute()
            text = data.decode("utf-8", "ignore") if isinstance(data, bytes) else str(data)
        else:
            text = svc.files().get_media(fileId=file_id).execute().decode("utf-8", "ignore")
        return {"ok": True, "name": meta["name"], "content": _clip(text)}

    try:
        return await asyncio.to_thread(_run)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}


async def gdrive_list(link: str) -> dict:
    gd = _gdrive_mod()
    for fn_name in ("list_folder", "gdrive_list", "list_files"):
        fn = getattr(gd, fn_name, None)
        if callable(fn):
            res = fn(link)
            return await res if asyncio.iscoroutine(res) else res
    return {"ok": False, "error": "app.gdrive chưa có hàm list_folder"}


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


# ---------------------------------------------------------------- worklog (v3.1)

async def task_save(title: str, detail: str = "", status: str = "open") -> dict:
    """Lưu việc đang làm. Không cần user_id vì memory đọc current_user của lượt."""
    return _memory().task_save(title, detail=detail, status=status)


async def task_list(include_done: bool = False) -> dict:
    return _memory().task_list(include_done=include_done)


async def task_done(id_or_title: str) -> dict:
    return _memory().task_done(id_or_title)


# ---------------------------------------------------------------- hẹn giờ (v3.2)

async def timer_set(when: str, text: str, repeat_secs: int = 0) -> dict:
    """Hẹn giờ. user_id/chat_id lấy từ context của lượt (memory.current_*)."""
    from core import agent

    uid = _memory().current_user.get()
    chat = _memory().current_chat.get()
    lang = _memory().current_lang.get() or "vi"
    if not chat:
        return {"ok": False, "error": "không xác định được chat để nhắc (thiếu chat_id)"}
    res = agent.set_timer(
        uid, chat, when, text, kind="remind", repeat_secs=int(repeat_secs or 0), lang=lang
    )
    if not res.get("ok"):
        return res
    return {
        "ok": True,
        "id": res["id"],
        "run_at": res["run_at_text"],
        "repeat": res.get("repeat_text") or "một lần",
        "message": (
            f"Đã hẹn {res['run_at_text']}"
            + (f" ({res['repeat_text']})" if res.get("repeat_text") else "")
            + ". Đúng giờ mình sẽ nhắn."
        ),
    }


async def timer_list(include_done: bool = False) -> dict:
    from core import agent

    rows = agent.list_timers(
        _memory().current_user.get(), include_done=bool(include_done), limit=30
    )
    items = [
        {
            "id": r["id"],
            "when": agent.fmt_ts(r["run_at"]),
            "repeat": agent._repeat_text(int(r["repeat_secs"])) if r["repeat_secs"] else "một lần",
            "status": r["status"],
            "text": (r["payload"] or "")[:200],
        }
        for r in rows
    ]
    return {"ok": True, "count": len(items), "timers": items}


async def timer_cancel(which: str = "all") -> dict:
    from core import agent

    res = agent.cancel_timer(_memory().current_user.get(), which)
    if res.get("ok"):
        res["message"] = f"Đã huỷ {res.get('cancelled', 0)} việc hẹn giờ."
    return res


# ---------------------------------------------------------------- MailHub tools
# CRAZYTOP điều khiển MailHub (cùng máy / cùng VPS) qua HTTP localhost:8770.
# Mọi hàm trả {"ok": bool, ...}; lỗi nối MailHub trả ok=False kèm câu tiếng Việt.

async def mailhub_status() -> dict:
    from app import mailhub_bridge as mh

    summ = await mh.state_summary()
    accs = summ.get("accounts") or []
    return {
        "ok": True,
        "version": summ.get("version"),
        "stats": summ.get("stats") or {},
        "count": len(accs),
        "accounts": accs[:40],
    }


async def mailhub_gmail(account: str = "") -> dict:
    from app import mailhub_bridge as mh

    res = await mh.open_gmail(account)
    acc = res["account"]
    return {
        "ok": True,
        "id": acc["id"],
        "email": acc["email"],
        "logged_in": (res.get("live") or {}).get("logged_in"),
        "closing_in": (res.get("live") or {}).get("closing_in"),
        "note": "Cửa sổ profile đang mở ở Gmail; nếu chưa đăng nhập thì đăng nhập 1 lần.",
    }


async def mailhub_inbox(account: str = "", limit: int = 10, unread_only: bool = False,
                        search: str = "") -> dict:
    from app import mailhub_bridge as mh

    res = await mh.inbox(account, limit=limit, unread_only=bool(unread_only), search=search or "")
    res["account"] = {"id": res["account"]["id"], "email": res["account"]["email"]}
    return res


async def mailhub_read(account: str = "", uid: str = "", folder: str = "INBOX") -> dict:
    from app import mailhub_bridge as mh

    res = await mh.read_mail(account, uid, folder=folder or "INBOX")
    mail = res.get("mail") or {}
    mail["body"] = _clip(str(mail.get("body") or ""), 8000)
    res["account"] = {"id": res["account"]["id"], "email": res["account"]["email"]}
    return res


async def mailhub_fb(kind: str = "like", accounts=None, limit: int = 0, targets=None) -> dict:
    from app import mailhub_bridge as mh

    refs = accounts or []
    if isinstance(refs, str):
        refs = [x.strip() for x in refs.replace(";", ",").split(",") if x.strip()]
    res = await mh.fb_run(kind or "like", list(refs), limit=(int(limit) if limit else None), targets=targets)
    res["accounts"] = [{"id": a["id"], "email": a["email"]} for a in res.get("accounts") or []]
    return res


async def mailhub_totp(account: str = "") -> dict:
    from app import mailhub_bridge as mh

    res = await mh.get_totp(account)
    res["account"] = {"id": res["account"]["id"], "email": res["account"]["email"]}
    return res


MAPPING = {
    "mailhub_status": mailhub_status,
    "mailhub_gmail": mailhub_gmail,
    "mailhub_inbox": mailhub_inbox,
    "mailhub_read": mailhub_read,
    "mailhub_fb": mailhub_fb,
    "mailhub_totp": mailhub_totp,
    "fetch_url": fetch_url,
    "video_info": video_info,
    "list_archive": list_archive,
    "extract_archive": extract_archive,
    "github_repo": github_repo,
    "github_read": github_read,
    "github_grep": github_grep,
    "gdrive_read": gdrive_read,
    "gdrive_list": gdrive_list,
    "note_save": note_save,
    "note_search": note_search,
    "task_save": task_save,
    "task_list": task_list,
    "task_done": task_done,
    "timer_set": timer_set,
    "timer_list": timer_list,
    "timer_cancel": timer_cancel,
    "run_shell": run_shell,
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