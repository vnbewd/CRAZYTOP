# -*- coding: utf-8 -*-
"""Đọc nội dung file người dùng gửi (ảnh xử lý ở app/vision.py).

Phạm vi:
- Nén: zip / rar / 7z / tar(.gz/.bz2/.xz)  → liệt kê + giải nén an toàn + gom text
- Tài liệu: docx / xlsx / pptx  → đọc XML bên trong bằng stdlib, không cần thư viện ngoài
- PDF: pypdf nếu có, không thì gọi pdftotext của hệ thống
- Text: txt / md / csv / json / xml / html / log / srt / vtt / yaml / code...

Nguyên tắc:
- KHÔNG bao giờ thực thi nội dung trong file.
- Chặn path traversal, chặn giải nén quá dung lượng, mọi output bị cắt theo hạn mức
  (file lạ có thể là zip-bomb hoặc file 500MB).
"""
from __future__ import annotations

import io
import json
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

MAX_FILE_CHARS = int(os.getenv("FILE_MAX_CHARS_PER_FILE", "8000"))
MAX_TOTAL_CHARS = int(os.getenv("FILE_MAX_TOTAL_CHARS", "20000"))
MAX_FILES = int(os.getenv("FILE_MAX_FILES", "40"))
MAX_ARCHIVE_MB = int(os.getenv("FILE_MAX_ARCHIVE_MB", os.getenv("TOOL_MAX_ARCHIVE_MB", "512")))
MAX_ENTRIES_SHOW = int(os.getenv("FILE_MAX_ENTRIES_SHOW", "200"))

ARCHIVE_EXT = {".zip", ".rar", ".7z", ".tar", ".gz", ".tgz", ".bz2", ".xz", ".tbz2"}
IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".heic", ".heif", ".tiff"}
OFFICE_EXT = {".docx", ".xlsx", ".pptx"}
TEXT_EXT = {
    ".txt", ".md", ".markdown", ".csv", ".tsv", ".json", ".jsonl", ".xml", ".html",
    ".htm", ".yaml", ".yml", ".log", ".srt", ".vtt", ".ini", ".conf", ".sql",
    ".py", ".js", ".ts", ".php", ".go", ".rs", ".java", ".c", ".cpp", ".h",
    ".css", ".sh", ".bat", ".toml", ".env.example",
}
PRIORITY = {".md": 0, ".txt": 1, ".csv": 2, ".json": 3, ".docx": 4, ".pdf": 5,
            ".xlsx": 6, ".pptx": 7, ".srt": 8, ".vtt": 8, ".html": 9}


# ------------------------------------------------------------------ phân loại

def kind_of(path: str | Path) -> str:
    """archive | image | office | pdf | text | other"""
    ext = Path(path).suffix.lower()
    if ext in ARCHIVE_EXT:
        return "archive"
    if ext in IMAGE_EXT:
        return "image"
    if ext in OFFICE_EXT:
        return "office"
    if ext == ".pdf":
        return "pdf"
    if ext in TEXT_EXT:
        return "text"
    # .tar.gz: Path.suffix chỉ thấy .gz nên đã nằm trong ARCHIVE_EXT
    return "other"


def human_size(n: int | float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f}{unit}" if unit == "B" else f"{n:.1f}{unit}"
        n /= 1024.0
    return f"{n:.1f}GB"


# ------------------------------------------------------------------ text

def _decode(data: bytes) -> str:
    """Đoán bảng mã: ưu tiên UTF-8, sau đó tiếng Việt cũ (cp1258/1252), cuối là latin-1."""
    for enc in ("utf-8-sig", "utf-8", "cp1258", "cp1252", "latin-1"):
        try:
            return data.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return data.decode("utf-8", "ignore")


def _clip(text: str, limit: int) -> tuple[str, bool]:
    text = (text or "").strip()
    if len(text) <= limit:
        return text, False
    return text[:limit] + f"\n…[cắt bớt, tổng {len(text)} ký tự]", True


def _xml_text(data: bytes) -> str:
    """Gom text từ XML: mỗi đoạn text một dòng, gộp xuống dòng liên tiếp."""
    try:
        root = ET.fromstring(data)
    except ET.ParseError:
        return ""
    parts = [n.strip() for n in root.itertext() if n and n.strip()]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(parts))


def _docx_text(raw: bytes) -> str:
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            xml = z.read("word/document.xml")
    except (KeyError, zipfile.BadZipFile):
        return ""
    text = _xml_text(xml)
    # XML word tách mỗi đoạn bằng w:p → chèn xuống dòng giữa các đoạn
    return text


def _pptx_text(raw: bytes) -> str:
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            slides = sorted(
                n for n in z.namelist() if re.match(r"ppt/slides/slide\d+\.xml$", n)
            )
            out = []
            for i, name in enumerate(slides, 1):
                out.append(f"— Slide {i} —\n{_xml_text(z.read(name))}")
            return "\n\n".join(out)
    except zipfile.BadZipFile:
        return ""


def _xlsx_text(raw: bytes) -> str:
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            shared: list[str] = []
            if "xl/sharedStrings.xml" in z.namelist():
                root = ET.fromstring(z.read("xl/sharedStrings.xml"))
                ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
                for si in root.iter(ns + "si"):
                    shared.append("".join(t.text or "" for t in si.iter(ns + "t")))
            sheets = sorted(n for n in z.namelist() if re.match(r"xl/worksheets/sheet\d+\.xml$", n))
            ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
            out = []
            for idx, name in enumerate(sheets[:10], 1):
                out.append(f"— Sheet {idx} —")
                root = ET.fromstring(z.read(name))
                lines = 0
                for row in root.iter(ns + "row"):
                    cells = []
                    for c in row.iter(ns + "c"):
                        v = c.find(ns + "v")
                        inline = c.find(ns + "is")
                        val = ""
                        if c.get("t") == "s" and v is not None and v.text:
                            try:
                                val = shared[int(v.text)]
                            except (ValueError, IndexError):
                                val = ""
                        elif inline is not None:
                            val = "".join(t.text or "" for t in inline.iter(ns + "t"))
                        elif v is not None and v.text:
                            val = v.text
                        if val:
                            cells.append(val.strip())
                    if cells:
                        out.append(" | ".join(cells))
                        lines += 1
                    if lines >= 400:
                        out.append("…[sheet còn dài, đã cắt]")
                        break
            return "\n".join(out)
    except zipfile.BadZipFile:
        return ""


def _pdf_text(raw: bytes) -> str:
    try:
        import pypdf  # type: ignore

        reader = pypdf.PdfReader(io.BytesIO(raw))
        pages = []
        for i, page in enumerate(reader.pages[:60], 1):
            try:
                pages.append(f"— Trang {i} —\n{page.extract_text() or ''}")
            except Exception:  # noqa: BLE001
                continue
        return "\n\n".join(pages)
    except Exception:  # noqa: BLE001 — chưa cài pypdf → thử binary hệ thống
        pass
    exe = shutil.which("pdftotext")
    if not exe:
        return ""
    tmp = Path(tempfile.mkdtemp(prefix="ct_pdf_")) / "in.pdf"
    try:
        tmp.write_bytes(raw)
        out = subprocess.run(
            [exe, "-l", "60", "-layout", str(tmp), "-"],
            capture_output=True, timeout=120,
        )
        return _decode(out.stdout)
    except Exception:  # noqa: BLE001
        return ""
    finally:
        shutil.rmtree(tmp.parent, ignore_errors=True)


def read_text_file(path: str | Path, max_chars: int | None = None) -> dict:
    """Đọc 1 file ra text. Trả dict ok/text/chars/truncated/kind/error."""
    p = Path(path)
    limit = int(max_chars or MAX_FILE_CHARS)
    if not p.exists() or not p.is_file():
        return {"ok": False, "error": "không tìm thấy file"}
    kind = kind_of(p)
    try:
        size = p.stat().st_size
        if kind == "pdf" or kind == "office":
            raw = p.read_bytes()
            if kind == "pdf":
                text = _pdf_text(raw)
                note = "" if text.strip() else "PDF này không có lớp text (bản scan) — cần OCR."
            elif p.suffix.lower() == ".docx":
                text, note = _docx_text(raw), ""
            elif p.suffix.lower() == ".xlsx":
                text, note = _xlsx_text(raw), ""
            else:
                text, note = _pptx_text(raw), ""
        elif kind == "text" or kind == "other":
            with open(p, "rb") as f:
                raw = f.read(min(size, 4 * 1024 * 1024))
            text = _decode(raw)
            note = "File nhị phân/không rõ định dạng — chỉ đọc phần đầu." if kind == "other" else ""
        else:
            return {"ok": False, "error": f"không phải file đọc được ({p.suffix})"}

        clipped, truncated = _clip(text, limit)
        return {
            "ok": True,
            "path": str(p),
            "name": p.name,
            "kind": kind,
            "size": size,
            "chars": len(text),
            "truncated": truncated,
            "note": note,
            "text": clipped,
        }
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}


# ------------------------------------------------------------------ archive

def _safe_join(dest: Path, name: str) -> Path:
    target = (dest / name).resolve()
    if not str(target).startswith(str(dest.resolve())):
        raise PermissionError("path traversal")
    return target


def list_entries(path: str | Path) -> dict:
    p = Path(path)
    if not p.exists():
        return {"ok": False, "error": "không tìm thấy file"}
    names: list[str] = []
    try:
        if zipfile.is_zipfile(p):
            with zipfile.ZipFile(p) as z:
                names = z.namelist()
        elif tarfile.is_tarfile(p):
            with tarfile.open(p) as tar:
                names = tar.getnames()
        elif p.suffix.lower() == ".7z":
            try:
                import py7zr  # type: ignore

                with py7zr.SevenZipFile(p) as z:
                    names = z.getnames()
            except Exception:  # noqa: BLE001
                names = _seven_zip_list(p)
        elif p.suffix.lower() == ".rar":
            try:
                import rarfile  # type: ignore

                with rarfile.RarFile(p) as z:
                    names = z.namelist()
            except Exception:  # noqa: BLE001
                names = _seven_zip_list(p)
        else:
            names = _seven_zip_list(p)
        if not names:
            return {"ok": False, "error": "không đọc được danh sách file (có thể đặt mật khẩu)"}
        return {"ok": True, "count": len(names), "entries": names[:MAX_ENTRIES_SHOW],
                "truncated": len(names) > MAX_ENTRIES_SHOW}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}


def _seven_zip_list(p: Path) -> list[str]:
    exe = shutil.which("7z") or shutil.which("7za") or shutil.which("7zz")
    if not exe:
        return []
    out = subprocess.run([exe, "l", "-ba", "-p", "", str(p)],
                         capture_output=True, text=True, timeout=180)
    lines = [line for line in out.stdout.splitlines() if line.strip()]
    names = []
    for line in lines:
        parts = line.split(maxsplit=5)
        if len(parts) == 6:
            names.append(parts[5])
    return names


def extract_to(path: str | Path, dest: Path) -> dict:
    """Giải nén an toàn vào dest. Trả danh sách file tương đối."""
    p = Path(path)
    dest.mkdir(parents=True, exist_ok=True)
    try:
        if zipfile.is_zipfile(p):
            with zipfile.ZipFile(p) as z:
                total = 0
                for info in z.infolist():
                    total += info.file_size
                    if total > MAX_ARCHIVE_MB * 1024 * 1024:
                        return {"ok": False, "error": f"giải nén vượt {MAX_ARCHIVE_MB}MB"}
                    _safe_join(dest, info.filename)
                z.extractall(dest)
        elif tarfile.is_tarfile(p):
            with tarfile.open(p) as tar:
                members = tar.getmembers()
                total = sum(m.size for m in members)
                if total > MAX_ARCHIVE_MB * 1024 * 1024:
                    return {"ok": False, "error": f"giải nén vượt {MAX_ARCHIVE_MB}MB"}
                for m in members:
                    _safe_join(dest, m.name)
                tar.extractall(dest)
        else:
            exe = shutil.which("7z") or shutil.which("7za") or shutil.which("7zz")
            if exe:
                out = subprocess.run([exe, "x", f"-o{dest}", "-y", "-p", "", str(p)],
                                     capture_output=True, text=True, timeout=600)
                if out.returncode != 0:
                    return {"ok": False, "error": (out.stderr or out.stdout).strip()[:300]}
            else:
                import py7zr  # type: ignore

                with py7zr.SevenZipFile(p) as z:
                    z.extractall(dest)
        files = [str(f.relative_to(dest)) for f in dest.rglob("*") if f.is_file()]
        return {"ok": True, "files": files}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}


def digest_archive(path: str | Path, max_chars: int | None = None) -> dict:
    """Liệt kê + đọc các file text bên trong nén, trả về 1 khối text gọn để model đọc."""
    p = Path(path)
    limit = int(max_chars or MAX_TOTAL_CHARS)
    listing = list_entries(p)
    if not listing.get("ok"):
        return listing
    dest = Path(tempfile.mkdtemp(prefix="ct_zip_"))
    try:
        got = extract_to(p, dest)
        if not got.get("ok"):
            return got
        files = []
        for rel in got["files"]:
            fp = dest / rel
            if not fp.is_file():
                continue
            files.append((fp, rel))
        # ưu tiên theo loại file rồi theo dung lượng
        files.sort(key=lambda t: (PRIORITY.get(t[0].suffix.lower(), 50), -t[0].stat().st_size))

        chunks: list[str] = []
        used = 0
        read_names: list[str] = []
        skipped: list[str] = []
        for fp, rel in files:
            if len(read_names) >= MAX_FILES or used >= limit:
                skipped.append(rel)
                continue
            if kind_of(fp) not in ("text", "office", "pdf"):
                skipped.append(rel)
                continue
            info = read_text_file(fp, max_chars=max(800, min(MAX_FILE_CHARS, limit - used)))
            if not info.get("ok") or not (info.get("text") or "").strip():
                skipped.append(rel)
                continue
            block = f"### {rel} ({human_size(fp.stat().st_size)})\n{info['text']}"
            chunks.append(block)
            used += len(block)
            read_names.append(rel)
        text = "\n\n".join(chunks)
        return {
            "ok": True,
            "path": str(p),
            "name": p.name,
            "kind": "archive",
            "count": listing["count"],
            "entries": listing["entries"],
            "entries_truncated": listing.get("truncated", False),
            "files_read": read_names,
            "files_skipped": skipped[:40],
            "chars": len(text),
            "truncated": used >= limit,
            "text": text,
        }
    finally:
        shutil.rmtree(dest, ignore_errors=True)


def tree_lines(entries: list[str], limit: int = 80) -> str:
    """Vẽ danh sách file gọn cho model đọc (dạng cây phẳng)."""
    return "\n".join(f"- {e}" for e in entries[:limit])


def summarize_meta(info: dict) -> str:
    """1 dòng mô tả file, dùng làm ngữ cảnh cho model."""
    kind = info.get("kind") or "file"
    bits = [f"{info.get('name', 'file')} · {kind}"]
    if info.get("size"):
        bits.append(human_size(info["size"]))
    if info.get("count"):
        bits.append(f"{info['count']} mục")
    if info.get("chars"):
        bits.append(f"{info['chars']} ký tự đọc được")
    return " · ".join(bits)


def json_preview(info: dict, n: int = 400) -> str:
    return json.dumps({k: v for k, v in info.items() if k != "text"},
                      ensure_ascii=False)[:n]
