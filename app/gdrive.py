# -*- coding: utf-8 -*-
"""Google Drive cho CRAZYTOP — đọc file & thư mục Drive bằng link dán vào chat.

Hỗ trợ 4 kiểu cấu hình, tự chọn cái mạnh nhất đang có:
  1. OAuth (đọc Drive của chính bạn):  GDRIVE_CLIENT_ID + GDRIVE_CLIENT_SECRET + GDRIVE_REFRESH_TOKEN
                                       (hoặc GDRIVE_TOKEN_JSON trỏ tới file token sinh bởi deploy/gdrive_token.py)
  2. Service account (Drive riêng, share cho email bot):
                                       GDRIVE_SA_JSON = đường dẫn file JSON (hoặc chính nội dung JSON)
  3. API key (chỉ file/thư mục công khai): GDRIVE_API_KEY
  4. Không cấu hình gì: vẫn đọc được file công khai dán link "Bất kỳ ai có liên kết".

Link nhận được:
    https://drive.google.com/file/d/<id>/view
    https://drive.google.com/drive/folders/<id>
    https://docs.google.com/document/d/<id>/edit
    https://docs.google.com/spreadsheets/d/<id>/edit#gid=0
    https://docs.google.com/presentation/d/<id>/edit
    https://drive.google.com/open?id=<id> | ?id=<id>
    hoặc chính <id>

Tất cả trả {"ok": bool, ...}. File tải về nằm trong WORKDIR/cache/drive, có giới hạn dung lượng.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import time
from pathlib import Path
from urllib.parse import quote, urlparse

import httpx

API = os.getenv("GDRIVE_API", "https://www.googleapis.com/drive/v3").rstrip("/")
OAUTH_URL = os.getenv("GDRIVE_OAUTH_URL", "https://oauth2.googleapis.com/token").rstrip("/")
DOCS = os.getenv("GDRIVE_DOCS", "https://docs.google.com").rstrip("/")
DL = os.getenv("GDRIVE_DL", "https://drive.google.com").rstrip("/")
TIMEOUT = float(os.getenv("GDRIVE_TIMEOUT", "40"))
MAX_MB = int(os.getenv("GDRIVE_MAX_MB", "60"))
MAX_CHARS = int(os.getenv("GDRIVE_MAX_CHARS", "16000"))
WORKDIR = Path(os.getenv("CRAZYTOP_WORKDIR", "/opt/crazytop/data")).resolve()
CACHE_DIR = Path(os.getenv("GDRIVE_CACHE_DIR", str(WORKDIR / "cache" / "drive")))

SA_JSON = os.getenv("GDRIVE_SA_JSON", "").strip()
API_KEY = os.getenv("GDRIVE_API_KEY", "").strip()
CLIENT_ID = os.getenv("GDRIVE_CLIENT_ID", "").strip()
CLIENT_SECRET = os.getenv("GDRIVE_CLIENT_SECRET", "").strip()
REFRESH_TOKEN = os.getenv("GDRIVE_REFRESH_TOKEN", "").strip()
TOKEN_JSON = os.getenv("GDRIVE_TOKEN_JSON", "").strip()

GOOGLE_MIMES = {
    "application/vnd.google-apps.document": ("doc", "text/plain", ".txt"),
    "application/vnd.google-apps.spreadsheet": ("sheet", "text/csv", ".csv"),
    "application/vnd.google-apps.presentation": ("slide", "text/plain", ".txt"),
    "application/vnd.google-apps.drawing": ("drawing", "image/png", ".png"),
}

_token: dict = {"value": "", "exp": 0.0}


class _DriveError(Exception):
    pass


# ---------------------------------------------------------------- parse

_ID_RE = re.compile(r"^[A-Za-z0-9_\-]{10,}$")


def parse_link(text: str) -> dict:
    """→ {"kind": "file|folder|doc|sheet|slide|unknown", "id": "..."}"""
    s = (text or "").strip().strip("<>\"'()[]，。 ")
    if not s:
        return {"kind": "unknown", "id": ""}
    if _ID_RE.match(s) and "/" not in s:
        return {"kind": "file", "id": s}

    u = urlparse(s if "://" in s else "https://" + s)
    host = u.hostname or ""
    if "google" not in host and "drive" not in host:
        return {"kind": "unknown", "id": ""}

    parts = [p for p in u.path.split("/") if p]
    for i, p in enumerate(parts[:-1]):
        if p in ("d", "folders") and _ID_RE.match(parts[i + 1]):
            fid = parts[i + 1]
            if "folders" in parts[: i + 1]:
                return {"kind": "folder", "id": fid}
            if "document" in parts:
                return {"kind": "doc", "id": fid}
            if "spreadsheets" in parts:
                return {"kind": "sheet", "id": fid}
            if "presentation" in parts:
                return {"kind": "slide", "id": fid}
            return {"kind": "file", "id": fid}
    qs = dict(x.split("=", 1) for x in u.query.split("&") if "=" in x)
    for key in ("id", "fileId"):
        if qs.get(key) and _ID_RE.match(qs[key]):
            return {"kind": "file", "id": qs[key]}
    return {"kind": "unknown", "id": ""}


def _is_public_link(text: str) -> bool:
    return "drive.google" in text or "docs.google" in text


# ---------------------------------------------------------------- auth

def _sa_info() -> dict | None:
    if not SA_JSON:
        return None
    try:
        if SA_JSON.lstrip().startswith("{"):
            return json.loads(SA_JSON)
        p = Path(SA_JSON)
        if p.exists():
            return json.loads(p.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None
    return None


def _oauth_creds() -> dict:
    """Gộp 3 nguồn: env riêng lẻ hoặc file token JSON."""
    if CLIENT_ID and CLIENT_SECRET and REFRESH_TOKEN:
        return {"client_id": CLIENT_ID, "client_secret": CLIENT_SECRET,
                "refresh_token": REFRESH_TOKEN}
    if TOKEN_JSON:
        try:
            d = json.loads(Path(TOKEN_JSON).read_text(encoding="utf-8"))
            if d.get("client_id") and d.get("client_secret") and d.get("refresh_token"):
                return d
        except Exception:  # noqa: BLE001
            pass
    return {}


def auth_mode() -> str:
    if _oauth_creds():
        return "oauth"
    if _sa_info():
        return "service_account"
    if API_KEY:
        return "api_key"
    return "public"


async def _access_token() -> str:
    """Token cho OAuth (refresh) hoặc service account (JWT). Cache 50 phút."""
    if _token["value"] and time.time() < _token["exp"]:
        return _token["value"]

    mode = auth_mode()
    if mode == "oauth":
        c = _oauth_creds()
        async with httpx.AsyncClient(timeout=TIMEOUT) as cl:
            r = await cl.post(OAUTH_URL, data={
                "client_id": c["client_id"],
                "client_secret": c["client_secret"],
                "refresh_token": c["refresh_token"],
                "grant_type": "refresh_token",
            })
        if r.status_code >= 400:
            raise _DriveError("Refresh token Google bị từ chối — chạy lại deploy/gdrive_token.py để lấy token mới.")
        d = r.json()
        _token["value"] = d.get("access_token", "")
        _token["exp"] = time.time() + int(d.get("expires_in", 3600)) - 600
        return _token["value"]

    if mode == "service_account":
        info = _sa_info()
        if not info:
            raise _DriveError("File JSON service account không đọc được.")
        try:
            from google.auth.transport.requests import Request  # type: ignore
            from google.oauth2 import service_account  # type: ignore
        except ImportError:
            raise _DriveError("Thiếu thư viện google-auth (pip install google-auth).")
        creds = service_account.Credentials.from_service_account_info(
            info, scopes=["https://www.googleapis.com/auth/drive.readonly"])
        await asyncio.to_thread(creds.refresh, Request())
        _token["value"] = creds.token or ""
        _token["exp"] = time.time() + 3000
        return _token["value"]

    return ""


async def _headers() -> dict:
    h = {"User-Agent": "CRAZYTOP/2.3"}
    tok = await _access_token()
    if tok:
        h["Authorization"] = f"Bearer {tok}"
    return h


def _params(extra: dict | None = None) -> dict:
    p = dict(extra or {})
    if not _token["value"] and API_KEY:
        p["key"] = API_KEY
    return p


def _err(status: int, body: str) -> str:
    if status == 404:
        return ("Không tìm thấy file (hoặc bot không có quyền xem). Nếu file riêng, share cho email "
                "service account hoặc dùng OAuth; nếu công khai thì đặt 'Bất kỳ ai có liên kết'.")
    if status in (401, 403):
        if "insufficient" in (body or "").lower() or "scope" in (body or "").lower():
            return "Token Drive thiếu quyền drive.readonly — cấp lại quyền rồi thử lại."
        return "Drive từ chối truy cập (file chưa share cho bot hoặc token hết hạn)."
    if status == 429:
        return "Drive đang giới hạn truy cập, thử lại sau ít phút."
    return f"Drive trả lỗi {status}."


# ---------------------------------------------------------------- meta / list

async def meta(fid: str) -> dict:
    h = await _headers()
    async with httpx.AsyncClient(timeout=TIMEOUT) as c:
        r = await c.get(f"{API}/files/{fid}",
                        params=_params({"fields": "id,name,mimeType,size,modifiedTime,webViewLink,owners(displayName)"}),
                        headers=h)
    if r.status_code >= 400:
        raise _DriveError(_err(r.status_code, r.text[:300]))
    d = r.json()
    return {
        "id": d.get("id") or fid,
        "name": d.get("name") or "file",
        "mime": d.get("mimeType") or "",
        "size": int(d.get("size") or 0),
        "modified": (d.get("modifiedTime") or "")[:10],
        "url": d.get("webViewLink") or f"{DL}/file/d/{fid}/view",
    }


async def list_folder(fid: str, limit: int = 100) -> dict:
    h = await _headers()
    q = f"'{fid}' in parents and trashed = false"
    async with httpx.AsyncClient(timeout=TIMEOUT) as c:
        r = await c.get(f"{API}/files",
                        params=_params({"q": q, "pageSize": str(min(limit, 200)),
                                        "fields": "files(id,name,mimeType,size)",
                                        "orderBy": "folder,name"}),
                        headers=h)
    if r.status_code >= 400:
        raise _DriveError(_err(r.status_code, r.text[:300]))
    files = r.json().get("files") or []
    out = []
    for f in files:
        mime = f.get("mimeType") or ""
        out.append({
            "id": f.get("id"),
            "name": f.get("name"),
            "mime": mime,
            "type": "folder" if mime == "application/vnd.google-apps.folder" else
                    ("google" if mime.startswith("application/vnd.google-apps") else
                     ("image" if mime.startswith("image/") else "file")),
            "size": int(f.get("size") or 0),
        })
    return {"ok": True, "id": fid, "count": len(out), "entries": out}


# ---------------------------------------------------------------- download

def _safe_name(name: str) -> str:
    base = os.path.basename(str(name or "file"))
    base = re.sub(r"[^\w.\- ()]+", "_", base, flags=re.UNICODE).strip(" ._")
    return (base or "file")[:80]


def _save(fid: str, name: str, data: bytes) -> Path:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    p = CACHE_DIR / f"{fid[:24]}_{_safe_name(name)}"
    p.write_bytes(data)
    return p


async def _download_public(kind: str, fid: str) -> tuple[bytes, str, str]:
    """Tải không cần auth: Docs/Sheets export thẳng, file thường qua uc?export=download."""
    if kind == "doc":
        url = f"{DOCS}/document/d/{fid}/export?format=txt"
        name, mime = "document.txt", "text/plain"
    elif kind == "sheet":
        url = f"{DOCS}/spreadsheets/d/{fid}/export?format=csv"
        name, mime = "spreadsheet.csv", "text/csv"
    elif kind == "slide":
        url = f"{DOCS}/presentation/d/{fid}/export?format=txt"
        name, mime = "presentation.txt", "text/plain"
    else:
        url = f"{DL}/uc?export=download&id={fid}"
        name, mime = "download", ""

    async with httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=True) as c:
        r = await c.get(url, headers={"User-Agent": "Mozilla/5.0"})
        ctype = r.headers.get("content-type", "")
        # file lớn: Google trả trang HTML xác nhận "vẫn tải"
        if "text/html" in ctype and b"download" in r.content[:4000].lower() and kind == "file":
            m = re.search(rb'name="confirm"\s+value="([^"]+)"', r.content)
            u2 = re.search(rb'id="uc-download-link"[^>]*href="([^"]+)"', r.content)
            if m:
                conf = m.group(1).decode()
                async with httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=True) as c2:
                    r = await c2.get(url, params={"confirm": conf},
                                     headers={"User-Agent": "Mozilla/5.0"})
            elif u2:
                href = u2.group(1).decode().replace("&amp;", "&")
                async with httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=True) as c2:
                    r = await c2.get(f"{DL}{href}" if href.startswith("/") else href,
                                     headers={"User-Agent": "Mozilla/5.0"})
            else:
                raise _DriveError("File này cần quyền truy cập (không phải 'Bất kỳ ai có liên kết'), "
                                  "hoặc Google đang chặn tải tự động với file lớn.")
    if r.status_code >= 400:
        raise _DriveError(_err(r.status_code, r.text[:200]))
    if len(r.content) > MAX_MB * 1024 * 1024:
        raise _DriveError(f"File lớn hơn {MAX_MB}MB — mình không tải hết.")
    return r.content, name, r.headers.get("content-type", "")


async def _download_api(fid: str, mime: str) -> tuple[bytes, str, str]:
    """Tải bằng token/API key: Google Docs/Sheets export, file thường alt=media."""
    h = await _headers()
    if mime in GOOGLE_MIMES:
        _, exp, ext = GOOGLE_MIMES[mime]
        async with httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=True) as c:
            r = await c.get(f"{API}/files/{fid}/export", params=_params({"mimeType": exp}), headers=h)
        if r.status_code >= 400:
            raise _DriveError(_err(r.status_code, r.text[:300]))
        return r.content, f"{fid[:8]}{ext}", exp
    async with httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=True) as c:
        async with c.stream("GET", f"{API}/files/{fid}", params=_params({"alt": "media"}), headers=h) as r:
            if r.status_code >= 400:
                body = (await r.aread())[:300].decode("utf-8", "ignore")
                raise _DriveError(_err(r.status_code, body))
            buf = bytearray()
            async for chunk in r.aiter_bytes(65536):
                if len(buf) + len(chunk) > MAX_MB * 1024 * 1024:
                    raise _DriveError(f"File lớn hơn {MAX_MB}MB — mình không tải hết.")
                buf.extend(chunk)
            return bytes(buf), fid, r.headers.get("content-type", "")


async def download(fid: str, name: str = "", mime: str = "") -> tuple[Path, str, str]:
    """Tải file về cache. Trả (path, name, content-type)."""
    if auth_mode() in ("oauth", "service_account", "api_key"):
        try:
            data, dname, ctype = await _download_api(fid, mime)
        except _DriveError as e:
            if auth_mode() == "api_key":     # API key chỉ đọc được file công khai → thử đường public
                data, dname, ctype = await _download_public("file", fid)
            else:
                raise
    else:
        data, dname, ctype = await _download_public("file", fid)
    p = await asyncio.to_thread(_save, fid, name or dname, data)
    return p, name or dname, ctype


# ---------------------------------------------------------------- read (main)

async def read(link: str, max_chars: int = MAX_CHARS) -> dict:
    """Đọc 1 link/thư mục Drive và trả nội dung sẵn sàng cho model."""
    parsed = parse_link(link)
    fid, kind = parsed["id"], parsed["kind"]
    if not fid:
        return {"ok": False, "error": "Link Google Drive không hợp lệ — dán đúng link file/thư mục."}

    mode = auth_mode()
    # chưa cấu hình gì và link không phải Google → không đọc được
    if mode == "public" and not _is_public_link(link):
        return {"ok": False, "error": "Cần cấu hình Drive (GDRIVE_*) để đọc file riêng."}

    try:
        if kind == "folder":
            info = await list_folder(fid)
            info["mode"] = "folder"
            info["url"] = f"{DL}/drive/folders/{fid}"
            return info

        try:
            info = await meta(fid)
        except _DriveError:
            # không có quyền metadata nhưng link công khai vẫn đọc được nội dung
            info = {"id": fid, "name": f"{kind or 'file'}", "mime": "", "size": 0,
                    "url": f"{DL}/file/d/{fid}/view", "modified": ""}

        mime = info.get("mime") or ""
        gkind = GOOGLE_MIMES.get(mime, (None, None, None))[0]
        public_kind = kind if kind in ("doc", "sheet", "slide") else (gkind or "file")

        # Google Docs/Sheets/Slides → text
        if public_kind in ("doc", "sheet", "slide"):
            if mode in ("oauth", "service_account", "api_key"):
                data, name, ctype = await _download_api(fid, mime or {
                    "doc": "application/vnd.google-apps.document",
                    "sheet": "application/vnd.google-apps.spreadsheet",
                    "slide": "application/vnd.google-apps.presentation",
                }[public_kind])
            else:
                data, name, ctype = await _download_public(public_kind, fid)
            text = data.decode("utf-8", "replace")
            text, cut = _clip(text, max_chars)
            return {"ok": True, "mode": public_kind, "name": info.get("name") or name,
                    "id": fid, "kind": "text", "text": text, "chars": len(text),
                    "truncated": cut, "url": info.get("url"), "modified": info.get("modified")}

        # ảnh → tải về, để tầng vision đọc
        if mime.startswith("image/"):
            p, name, _ = await download(fid, info.get("name") or "", mime)
            return {"ok": True, "mode": "image", "name": name, "id": fid, "kind": "image",
                    "path": str(p), "size": p.stat().st_size, "url": info.get("url")}

        # file thường → tải về rồi để fileintel đọc (docx/xlsx/pptx/pdf/zip/txt...)
        p, name, ctype = await download(fid, info.get("name") or "", mime)
        from app import fileintel  # import muộn: không cần khi chỉ liệt kê thư mục

        k = fileintel.kind_of(p)
        if k == "archive":
            r = await asyncio.to_thread(fileintel.digest_archive, p, max_chars)
        elif k == "image":
            return {"ok": True, "mode": "image", "name": name, "id": fid, "kind": "image",
                    "path": str(p), "size": p.stat().st_size, "url": info.get("url")}
        else:
            r = await asyncio.to_thread(fileintel.read_text_file, p, max_chars)
        if not r.get("ok"):
            return {"ok": False, "error": r.get("error") or "Không đọc được file này.",
                    "name": name, "url": info.get("url")}
        return {
            "ok": True, "mode": "file", "name": name, "id": fid, "kind": r.get("kind") or k,
            "path": str(p), "entries": (r.get("entries") or [])[:200],
            "count": r.get("count"), "text": r.get("text") or "",
            "chars": r.get("chars"), "truncated": bool(r.get("truncated")),
            "url": info.get("url"), "modified": info.get("modified"),
        }
    except _DriveError as e:
        return {"ok": False, "error": str(e)}
    except httpx.HTTPError as e:
        return {"ok": False, "error": f"Không nối được Google Drive ({type(e).__name__}). Kiểm tra mạng VPS."}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"Lỗi đọc Drive: {type(e).__name__}: {e}"}


def _clip(text: str, n: int) -> tuple[str, bool]:
    text = (text or "").strip()
    if len(text) <= n:
        return text, False
    return text[:n] + "\n…(còn nữa, đã cắt bớt)", True


def status() -> dict:
    mode = auth_mode()
    hint = {
        "oauth": "OK — đọc Drive của chủ tài khoản (OAuth refresh token).",
        "service_account": "OK — đọc file/thư mục đã share cho email service account.",
        "api_key": "Chỉ đọc được file công khai (API key).",
        "public": "Chưa cấu hình — chỉ đọc được file công khai dán link.",
    }[mode]
    return {"ok": True, "mode": mode, "hint": hint, "max_mb": MAX_MB}
