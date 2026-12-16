# -*- coding: utf-8 -*-
"""Nhận link trong tin nhắn → đọc thật nội dung → trả về khối ngữ cảnh cho model.

Dùng cho cả 2 đường:
    - bot dán link vào chat (handler gọi /link)   → không phụ thuộc model có gọi tool đúng hay không
    - model tự gọi tool github_repo / gdrive_read trong lúc chat
"""
from __future__ import annotations

import re
from urllib.parse import urlparse

import httpx

GITHUB_RE = re.compile(r"(?:https?://)?(?:www\.)?github\.com/[\w.\-]+/[\w.\-]+[^\s<>\"']*", re.I)
DRIVE_RE = re.compile(
    r"(?:https?://)?(?:drive|docs)\.google\.com/[^\s<>\"']+", re.I
)
BARE_REPO_RE = re.compile(r"(?<![\w/.-])([\w.\-]{2,39}/[\w.\-]{2,100})(?![\w/.-])")

MAX_LINKS = int(3)
MAX_TOTAL_CHARS = int(24000)


def detect(text: str) -> list[dict]:
    """Trả danh sách link đã khử trùng, giữ thứ tự xuất hiện."""
    found: list[dict] = []
    seen: set[str] = set()
    body = text or ""

    for m in GITHUB_RE.finditer(body):
        url = m.group(0).rstrip(".,;)]}")
        if url in seen:
            continue
        seen.add(url)
        found.append({"kind": "github", "url": url if url.startswith("http") else "https://" + url})

    for m in DRIVE_RE.finditer(body):
        url = m.group(0).rstrip(".,;)]}")
        if url in seen:
            continue
        seen.add(url)
        found.append({"kind": "drive", "url": url if url.startswith("http") else "https://" + url})

    if not found:
        for m in BARE_REPO_RE.finditer(body):
            cand = m.group(1)
            if any(x in cand.lower() for x in ("http", "www.", ".com/", ".vn/", ".io/")):
                continue
            if "/" not in cand or cand.startswith("/"):
                continue
            seen.add(cand)
            found.append({"kind": "github", "url": cand})
            break
    return found[:MAX_LINKS]


def strip_links(text: str) -> str:
    body = GITHUB_RE.sub(" ", text or "")
    body = DRIVE_RE.sub(" ", body)
    return re.sub(r"\s{2,}", " ", body).strip()


async def resolve(url: str, kind: str) -> dict:
    """Đọc 1 link → khối ngữ cảnh."""
    try:
        if kind == "github":
            from app import github

            target = github.parse_target(url)
            if not target.get("repo"):
                return {"ok": False, "kind": "github", "url": url,
                        "error": "Link GitHub không hợp lệ (cần dạng github.com/owner/repo)."}
            ref, path = target.get("ref") or "", target.get("path") or ""
            raw_ref_path = target.get("raw_ref_path") or ""
            r = await github.digest(target["repo"], path=path, ref=ref)
            if not r.get("ok") and raw_ref_path:
                # link dạng /tree/<ref có dấu />... → dò từng cách tách
                for i in range(len(raw_ref_path.split("/")) - 1, 0, -1):
                    segs = raw_ref_path.split("/")
                    ref2, path2 = segs[0] if i == 1 else "/".join(segs[:i]), "/".join(segs[i:])
                    r2 = await github.digest(target["repo"], path=path2, ref=ref2)
                    if r2.get("ok"):
                        r = r2
                        break
            if not r.get("ok"):
                return {"ok": False, "kind": "github", "url": url, "repo": target["repo"],
                        "error": r.get("error") or "Không đọc được repo."}
            meta = r.get("meta") or {}
            title = f"{meta.get('repo') or target['repo']}@{meta.get('ref') or 'main'}"
            if path:
                title += f"/{path}"
            return {
                "ok": True,
                "kind": "github",
                "url": meta.get("url") or url,
                "title": title,
                "mode": r.get("mode"),
                "text": r.get("text") or "",
                "entries": r.get("entries") or [],
                "files_read": r.get("files_read") or [],
                "truncated": bool(r.get("truncated")),
                "meta": meta,
            }

        if kind == "drive":
            from app import gdrive

            r = await gdrive.read(url)
            if not r.get("ok"):
                return {"ok": False, "kind": "drive", "url": url,
                        "error": r.get("error") or "Không đọc được file Drive."}
            return {
                "ok": True,
                "kind": "drive",
                "url": r.get("url") or url,
                "title": r.get("name") or "Google Drive",
                "mode": r.get("mode"),
                "text": r.get("text") or "",
                "entries": r.get("entries") or [],
                "path": r.get("path"),
                "file_kind": r.get("kind"),
                "truncated": bool(r.get("truncated")),
            }

        return {"ok": False, "kind": kind, "url": url, "error": "Loại link không hỗ trợ."}
    except httpx.HTTPError as e:
        return {"ok": False, "kind": kind, "url": url,
                "error": f"Không nối được dịch vụ ({type(e).__name__})."}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "kind": kind, "url": url, "error": f"{type(e).__name__}: {e}"}


def _entries_preview(entries: list[dict], limit: int = 60) -> str:
    lines = []
    for e in entries[:limit]:
        path = e.get("path") or e.get("name") or ""
        if not path:
            continue
        if e.get("type") == "dir":
            lines.append(f"- {path}/")
        else:
            size = e.get("size") or 0
            lines.append(f"- {path}" + (f" ({size // 1024}KB)" if size else ""))
    return "\n".join(lines)


async def build_context(text: str, max_chars: int = MAX_TOTAL_CHARS) -> dict:
    """Đọc mọi link trong tin nhắn → {"ok","blocks","images","errors","question"}."""
    links = detect(text)
    if not links:
        return {"ok": False, "reason": "no_link", "blocks": [], "images": [], "errors": []}

    blocks: list[str] = []
    sources: list[dict] = []
    images: list[str] = []
    errors: list[str] = []
    used = 0

    for link in links:
        r = await resolve(link["url"], link["kind"])
        if not r.get("ok"):
            errors.append(f"{link['url']}: {r.get('error')}")
            continue
        if r.get("file_kind") == "image" and r.get("path"):
            images.append(r["path"])
            blocks.append(f"NGUỒN: ảnh trên Google Drive — {r['title']} ({r['url']})\n(ảnh đã tải về, nội dung xem ở phần mô tả ảnh)")
            sources.append({"kind": "drive", "title": r["title"], "url": r["url"], "mode": "image"})
            continue

        head = f"NGUỒN: {('GitHub' if r['kind'] == 'github' else 'Google Drive')} — {r['title']} ({r['url']})"
        body = r.get("text") or ""
        entries = r.get("entries") or []
        parts = [head]
        if entries:
            parts.append("DANH SÁCH:\n" + _entries_preview(entries))
        if body:
            parts.append("NỘI DUNG:\n" + body)
        if r.get("truncated"):
            parts.append("(nội dung đã bị cắt bớt vì dài)")
        chunk = "\n".join(parts)
        room = max_chars - used
        if room <= 500:
            break
        chunk = chunk[:room]
        used += len(chunk)
        blocks.append(chunk)
        sources.append({"kind": r["kind"], "title": r["title"], "url": r["url"],
                        "mode": r.get("mode"), "truncated": bool(r.get("truncated")),
                        "entries": len(entries)})

    return {
        "ok": bool(blocks),
        "blocks": blocks,
        "sources": sources,
        "images": images,
        "errors": errors,
        "question": strip_links(text),
    }


def host_of(url: str) -> str:
    try:
        return urlparse(url if "://" in url else "https://" + url).hostname or ""
    except Exception:  # noqa: BLE001
        return ""
