# -*- coding: utf-8 -*-
"""GitHub thật cho CRAZYTOP — đọc repo, cây thư mục, file, tìm trong code.

Nguyên tắc:
- Chỉ REST API, KHÔNG cần `git` trên VPS, KHÔNG clone vào ổ đĩa (trừ khi cần grep → zipball tạm).
- Repo công khai: không cần token. Repo riêng: đặt GITHUB_TOKEN (fine-grained, quyền
  Contents: Read-only là đủ).
- Mọi lỗi trả dict {"ok": false, "error": "<câu tiếng Việt>"} — không ném ra ngoài,
  không bao giờ để token lọt vào thông báo lỗi.
- Mọi nội dung trả về đều bị cắt ngắn trước khi vào ngữ cảnh model.

Biến môi trường:
    GITHUB_TOKEN            token (tuỳ chọn; bắt buộc với repo riêng)
    GITHUB_API              mặc định https://api.github.com
    GITHUB_TIMEOUT          giây, mặc định 25
    GITHUB_MAX_FILE_BYTES   mặc định 2_000_000
    GITHUB_MAX_TREE         số mục tối đa liệt kê, mặc định 3000
    GITHUB_MAX_ZIP_MB       giới hạn tải zipball khi grep, mặc định 60
    GITHUB_CACHE_DIR        mặc định <CRAZYTOP_WORKDIR>/cache/github
"""
from __future__ import annotations

import base64
import io
import os
import re
import time
import zipfile
from pathlib import Path
from urllib.parse import urlparse

import httpx

API = os.getenv("GITHUB_API", "https://api.github.com").rstrip("/")
TOKEN = os.getenv("GITHUB_TOKEN", "").strip()
TIMEOUT = float(os.getenv("GITHUB_TIMEOUT", "25"))
MAX_FILE_BYTES = int(os.getenv("GITHUB_MAX_FILE_BYTES", "2000000"))
MAX_TREE = int(os.getenv("GITHUB_MAX_TREE", "3000"))
MAX_ZIP_MB = int(os.getenv("GITHUB_MAX_ZIP_MB", "60"))
WORKDIR = Path(os.getenv("CRAZYTOP_WORKDIR", "/opt/crazytop/data")).resolve()
CACHE_DIR = Path(os.getenv("GITHUB_CACHE_DIR", str(WORKDIR / "cache" / "github")))
CACHE_TTL = int(os.getenv("GITHUB_CACHE_TTL", "3600"))

SKIP_DIRS = {
    ".git", "node_modules", "__pycache__", ".venv", "venv", "dist", "build",
    ".next", ".idea", ".vscode", "target", "vendor", ".mypy_cache", ".pytest_cache",
}
TEXT_EXT = {
    ".md", ".markdown", ".txt", ".rst", ".py", ".js", ".mjs", ".cjs", ".ts", ".tsx",
    ".jsx", ".vue", ".php", ".go", ".rs", ".java", ".kt", ".c", ".h", ".cpp", ".hpp",
    ".cs", ".rb", ".swift", ".sql", ".sh", ".bash", ".yml", ".yaml", ".toml", ".ini",
    ".cfg", ".conf", ".env.example", ".json", ".jsonl", ".csv", ".tsv", ".xml", ".html",
    ".htm", ".css", ".scss", ".sass", ".less", ".dockerfile", ".gitignore", ".lock",
}
PRIORITY_NAMES = (
    "readme", "requirements.txt", "pyproject.toml", "package.json", "setup.py",
    "dockerfile", "docker-compose.yml", "makefile", "cargo.toml", "go.mod",
    "main.py", "app.py", "server.py", "index.js", "index.ts", "bot.py",
)

_REPO_RE = re.compile(r"^[\w.\-]+/[\w.\-]+$")


# ---------------------------------------------------------------- helpers

def _headers() -> dict:
    h = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "CRAZYTOP/2.3",
    }
    if TOKEN:
        h["Authorization"] = f"Bearer {TOKEN}"
    return h


def _msg_for(status: int, body: str) -> str:
    """Dịch mã lỗi GitHub thành 1 câu người dùng hiểu được."""
    if status == 404:
        return "Không tìm thấy repo/đường dẫn này. Nếu là repo riêng thì cần cấu hình GITHUB_TOKEN."
    if status in (401, 403):
        low = (body or "").lower()
        if "rate limit" in low:
            return "GitHub đang giới hạn lượt gọi (hết quota 60 lượt/giờ cho khách). Cấu hình GITHUB_TOKEN để có 5000 lượt/giờ."
        return "GitHub từ chối truy cập (token sai hoặc không đủ quyền đọc repo này)."
    if status == 409:
        return "Repo này đang rỗng (chưa có commit nào)."
    if status == 451:
        return "GitHub chặn nội dung này vì lý do pháp lý."
    return f"GitHub trả lỗi {status}."


async def _get(path: str, params: dict | None = None, raw: bool = False):
    url = path if path.startswith("http") else f"{API}{path}"
    async with httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=True) as c:
        r = await c.get(url, params=params, headers=_headers())
    if r.status_code >= 400:
        raise _GhError(_msg_for(r.status_code, r.text[:300]), r.status_code)
    return r if raw else r.json()


class _GhError(Exception):
    def __init__(self, msg: str, status: int = 0):
        super().__init__(msg)
        self.status = status


# ---------------------------------------------------------------- parse

def parse_target(text: str) -> dict:
    """Nhận mọi kiểu người dùng hay dán → {"repo","ref","path"}.

    Nhận:
        vnbewd/Crazytop
        https://github.com/vnbewd/Crazytop
        https://github.com/vnbewd/Crazytop/tree/main/bot
        https://github.com/vnbewd/Crazytop/blob/main/bot/ai.py
        git@github.com:vnbewd/Crazytop.git
    """
    s = (text or "").strip().strip("<>\"'()[]")
    s = s.split("?")[0].split("#")[0]
    if not s:
        return {"repo": "", "ref": "", "path": "", "kind": ""}

    kind = "repo"
    if s.startswith("git@github.com:") or s.startswith("ssh://git@github.com/"):
        s = s.split(":", 1)[1] if s.startswith("git@") else s.split("github.com/", 1)[1]
        segs = [x for x in s.split("/") if x]
        segs[-1] = segs[-1].removesuffix(".git")
        return {"repo": "/".join(segs[:2]), "ref": "", "path": "/".join(segs[2:]), "kind": kind}

    if "github.com" in s:
        u = urlparse(s if "://" in s else "https://" + s)
        segs = [x for x in u.path.split("/") if x]
        if len(segs) < 2:
            return {"repo": "", "ref": "", "path": "", "kind": "", "error": "link_github_khong_hop_le"}
        repo = f"{segs[0]}/{segs[1].removesuffix('.git')}"
        if len(segs) >= 4 and segs[2] in ("tree", "blob", "raw", "commits", "releases", "issues", "pull", "actions"):
            verb = segs[2]
            if verb in ("tree", "blob"):
                kind = "dir" if verb == "tree" else "file"
                # ref có thể chứa dấu / → trả nguyên phần còn lại, để digest tự dò
                return {"repo": repo, "ref": segs[3], "path": "/".join(segs[4:]), "kind": kind,
                        "raw_ref_path": "/".join(segs[3:])}
            return {"repo": repo, "ref": "", "path": "", "kind": "repo"}
        return {"repo": repo, "ref": "", "path": "", "kind": kind}

    s = s.rstrip("/")
    segs = [x for x in s.split("/") if x]
    if len(segs) >= 2 and _REPO_RE.match("/".join(segs[:2])):
        return {"repo": f"{segs[0]}/{segs[1].removesuffix('.git')}", "ref": "",
                "path": "/".join(segs[2:]), "kind": "dir" if len(segs) > 2 else kind}
    return {"repo": "", "ref": "", "path": "", "kind": "", "error": "link_github_khong_hop_le"}


# ---------------------------------------------------------------- core reads

async def repo_meta(repo: str) -> dict:
    d = await _get(f"/repos/{repo}")
    return {
        "repo": d.get("full_name"),
        "description": d.get("description") or "",
        "default_branch": d.get("default_branch") or "main",
        "language": d.get("language") or "",
        "stars": d.get("stargazers_count"),
        "forks": d.get("forks_count"),
        "private": bool(d.get("private")),
        "size_kb": d.get("size"),
        "pushed_at": d.get("pushed_at"),
        "url": d.get("html_url"),
        "license": ((d.get("license") or {}).get("spdx_id") or ""),
        "archived": bool(d.get("archived")),
    }


async def list_dir(repo: str, path: str = "", ref: str = "") -> dict:
    params = {"ref": ref} if ref else {}
    data = await _get(f"/repos/{repo}/contents/{path.strip('/')}", params=params or None)
    if isinstance(data, dict):        # người dùng trỏ đúng 1 file
        return {"ok": True, "kind": "file", "entry": _entry(data)}
    entries = [_entry(x) for x in data]
    entries.sort(key=lambda e: (e["type"] != "dir", e["name"].lower()))
    return {"ok": True, "kind": "dir", "count": len(entries), "entries": entries[:MAX_TREE]}


def _entry(x: dict) -> dict:
    return {
        "name": x.get("name"),
        "path": x.get("path"),
        "type": "dir" if x.get("type") == "dir" else "file",
        "size": x.get("size") or 0,
        "sha": (x.get("sha") or "")[:10],
    }


async def read_file(repo: str, path: str, ref: str = "") -> dict:
    params = {"ref": ref} if ref else {}
    data = await _get(f"/repos/{repo}/contents/{path.strip('/')}", params=params or None)
    if isinstance(data, list):
        return {"ok": False, "error": "Đường dẫn này là thư mục — dùng github_repo để liệt kê."}
    size = data.get("size") or 0
    if size > MAX_FILE_BYTES:
        return {"ok": False, "error": f"File lớn ({size // 1024}KB) — mình chỉ đọc file dưới "
                                     f"{MAX_FILE_BYTES // 1024}KB. Bạn mở trực tiếp trên GitHub nhé."}
    ext = Path(path).suffix.lower()
    if ext in {".png", ".jpg", ".jpeg", ".gif", ".webp", ".zip", ".gz", ".pdf", ".exe",
               ".so", ".dll", ".mp4", ".mp3", ".woff", ".ttf", ".ico"}:
        return {"ok": True, "kind": "binary", "path": path, "size": size, "ext": ext,
                "text": f"(file nhị phân {ext}, {size // 1024}KB — không đọc thành chữ được)",
                "sha": (data.get("sha") or "")[:10]}
    raw = data.get("content") or ""
    try:
        text = base64.b64decode(raw).decode("utf-8", "replace") if raw else ""
    except Exception:  # noqa: BLE001
        text = ""
    return {
        "ok": True,
        "kind": "text",
        "path": data.get("path") or path,
        "size": size,
        "sha": (data.get("sha") or "")[:10],
        "text": text,
        "url": data.get("html_url") or "",
    }


async def tree(repo: str, ref: str = "") -> dict:
    """Cây đệ quy 1 lần gọi — dùng để trả lời 'repo có gì' mà không tốn 100 request."""
    branch = ref
    if not branch:
        branch = (await repo_meta(repo))["default_branch"]
    d = await _get(f"/repos/{repo}/git/trees/{branch}", params={"recursive": "1"})
    items = []
    for x in d.get("tree") or []:
        p = x.get("path") or ""
        if any(part in SKIP_DIRS for part in p.split("/")):
            continue
        items.append({"path": p, "type": "dir" if x.get("type") == "tree" else "file",
                      "size": x.get("size") or 0})
        if len(items) >= MAX_TREE:
            break
    return {"ok": True, "ref": branch, "truncated": bool(d.get("truncated")) or len(items) >= MAX_TREE,
            "count": len(items), "tree": items}


def _is_text(path: str) -> bool:
    p = Path(path)
    if p.suffix.lower() in TEXT_EXT:
        return True
    return p.name.lower() in {"readme", "makefile", "dockerfile", "license", "procfile"}


def _priority(path: str) -> tuple[int, int, str]:
    name = Path(path).name.lower()
    for i, key in enumerate(PRIORITY_NAMES):
        if name == key or name.startswith(key):
            return (0, i, path)
    return (1, len(path), path)


def _clip(text: str, n: int) -> tuple[str, bool]:
    if len(text) <= n:
        return text, False
    return text[:n], True


async def digest(
    repo: str,
    path: str = "",
    ref: str = "",
    max_files: int = 18,
    max_chars: int = 16000,
) -> dict:
    """Đọc 'cả repo' trong vài request: meta + cây + README + các file chính."""
    repo = (repo or "").strip().strip("/")
    if not repo or "/" not in repo:
        return {"ok": False, "error": "Cần đúng dạng owner/repo, ví dụ vnbewd/Crazytop"}

    try:
        meta = await repo_meta(repo)
        branch = ref or meta["default_branch"]
        meta["ref"] = branch

        # người dùng trỏ thẳng 1 file
        if path and _is_text(path):
            try:
                f = await read_file(repo, path, branch)
                if f.get("ok") and f.get("kind") == "text":
                    text, cut = _clip(f["text"], max_chars)
                    return {"ok": True, "mode": "file", "meta": meta,
                            "entries": [{"path": path, "type": "file", "size": f.get("size") or 0}],
                            "files_read": [path], "text": text,
                            "chars": len(f["text"]), "truncated": cut,
                            "url": f"{meta['url']}/blob/{branch}/{path}"}
            except _GhError:
                pass    # fallback: coi như thư mục

        listing = await list_dir(repo, path, branch)
        entries = listing.get("entries") or ([listing["entry"]] if listing.get("kind") == "file" else [])

        # thư mục con + file, ưu tiên README và file cấu hình
        files = [e for e in entries if e["type"] == "file" and _is_text(e["path"])]
        files.sort(key=lambda e: _priority(e["path"]))
        files = [e for e in files if (e.get("size") or 0) <= MAX_FILE_BYTES][: max(1, max_files)]

        parts: list[str] = []
        used = 0
        read_ok: list[str] = []
        for e in files:
            if used >= max_chars:
                break
            room = min(max_chars - used, 6000)
            try:
                r = await read_file(repo, e["path"], branch)
            except _GhError as err:
                parts.append(f"### {e['path']}\n(không đọc được: {err})")
                continue
            if not r.get("ok") or r.get("kind") != "text":
                continue
            text, cut = _clip(r["text"], room)
            parts.append(f"### {e['path']}\n{text}{'…' if cut else ''}")
            used += len(text)
            read_ok.append(e["path"])

        if not read_ok:
            parts.append("(không có file text nào đọc được ở mức này — xem danh sách cây bên trên)")

        return {
            "ok": True,
            "mode": "dir",
            "meta": meta,
            "entries": entries[:200],
            "files_read": read_ok,
            "text": "\n\n".join(parts),
            "chars": used,
            "truncated": used >= max_chars,
            "url": f"{meta['url']}/tree/{branch}/{path}".rstrip("/"),
        }
    except _GhError as e:
        return {"ok": False, "error": str(e)}
    except httpx.HTTPError as e:
        return {"ok": False, "error": f"Không nối được GitHub ({type(e).__name__}). Kiểm tra mạng VPS."}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"Lỗi đọc repo: {type(e).__name__}: {e}"}


# ---------------------------------------------------------------- grep

def _cache_path(repo: str, ref: str) -> Path:
    safe = repo.replace("/", "__")
    return CACHE_DIR / f"{safe}@{ref.replace('/', '_') or 'default'}.zip"


async def _zipball(repo: str, ref: str) -> Path:
    dest = _cache_path(repo, ref)
    if dest.exists() and time.time() - dest.stat().st_mtime < CACHE_TTL:
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    url = f"{API}/repos/{repo}/zipball/{ref}" if ref else f"{API}/repos/{repo}/zipball"
    limit = MAX_ZIP_MB * 1024 * 1024
    tmp = dest.with_suffix(".part")
    async with httpx.AsyncClient(timeout=120, follow_redirects=True) as c:
        async with c.stream("GET", url, headers=_headers()) as r:
            if r.status_code >= 400:
                raise _GhError(_msg_for(r.status_code, ""), r.status_code)
            total = 0
            with open(tmp, "wb") as f:
                async for chunk in r.aiter_bytes(65536):
                    total += len(chunk)
                    if total > limit:
                        f.close()
                        tmp.unlink(missing_ok=True)
                        raise _GhError(f"Repo lớn hơn {MAX_ZIP_MB}MB — mình không tải hết để tìm. "
                                       f"Dùng github_repo để đọc từng thư mục.")
                    f.write(chunk)
    tmp.replace(dest)
    return dest


async def grep(repo: str, pattern: str, ref: str = "", max_hits: int = 40, max_file_kb: int = 400) -> dict:
    """Tìm 1 chuỗi/regex trong toàn bộ repo công khai (tải zipball 1 lần, có cache)."""
    try:
        zp = await _zipball(repo, ref)
    except _GhError as e:
        return {"ok": False, "error": str(e)}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"Không tải được repo: {type(e).__name__}"}

    try:
        rx = re.compile(pattern, re.IGNORECASE)
    except re.error as e:
        return {"ok": False, "error": f"Regex không hợp lệ: {e}"}

    hits: list[dict] = []
    scanned = 0
    try:
        with zipfile.ZipFile(zp) as z:
            for info in z.infolist():
                if info.is_dir() or info.file_size > max_file_kb * 1024:
                    continue
                if any(part in SKIP_DIRS for part in info.filename.split("/")):
                    continue
                if not _is_text(info.filename):
                    continue
                try:
                    raw = z.read(info)
                    text = raw.decode("utf-8", "replace")
                except Exception:  # noqa: BLE001
                    continue
                scanned += 1
                for i, line in enumerate(text.splitlines(), 1):
                    if rx.search(line):
                        hits.append({"path": info.filename.split("/", 1)[-1],
                                     "line": i, "text": line.strip()[:200]})
                        if len(hits) >= max_hits:
                            raise StopIteration
    except StopIteration:
        pass
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"Lỗi đọc zipball: {type(e).__name__}"}
    return {"ok": True, "repo": repo, "pattern": pattern, "scanned": scanned,
            "hits": hits, "count": len(hits)}


# ---------------------------------------------------------------- status

def status() -> dict:
    return {
        "ok": True,
        "configured": bool(TOKEN),
        "api": API,
        "rate": "5000 lượt/giờ (có token)" if TOKEN else "60 lượt/giờ (không token)",
        "max_zip_mb": MAX_ZIP_MB,
    }
