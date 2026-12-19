# -*- coding: utf-8 -*-
"""Module rip PDF -> TXT cho CRAZYTOP (PC-native Windows, D:\\CRAZYTOP).

Hỗ trợ 2 chế độ tự động:
  1. Đọc text layer trực tiếp (ưu tiên `pymupdf` / `fitz` nếu có, sau đó `pypdf`).
  2. Fallback OCR bằng Tesseract v5.5.3 + Pillow cho các trang PDF scan/ít chữ
     (cần `pymupdf` để render trang sang ảnh PNG/PIL mà không cần Poppler).

Cách dùng dòng lệnh:
    python app/pdf_ripper.py "duong_dan_file.pdf"
    python app/pdf_ripper.py "duong_dan_file.pdf" "data/exports/ket_qua.txt" --lang vie+eng
"""
from __future__ import annotations

import argparse
import io
import os
from pathlib import Path

WIN_TESSERACT = r"C:\Program Files\Tesseract-OCR\tesseract.exe"


def _configure_tesseract() -> None:
    try:
        import pytesseract
    except Exception:
        return
    if os.name == "nt" and Path(WIN_TESSERACT).exists():
        pytesseract.pytesseract.tesseract_cmd = WIN_TESSERACT


def _ocr_pil_image(img, lang: str = "vie+eng") -> str:
    try:
        import pytesseract
        from PIL import ImageOps
    except Exception as exc:
        return f"[Thiếu pytesseract/Pillow để OCR: {exc}]"

    _configure_tesseract()
    try:
        gray = ImageOps.exif_transpose(img).convert("L")
        text = pytesseract.image_to_string(gray, lang=lang, config="--psm 6")
        return (text or "").strip()
    except Exception as exc:
        return f"[Lỗi OCR trang PDF: {exc}]"


def rip_pdf_bytes_to_text(
    pdf_bytes: bytes,
    *,
    lang: str = "vie+eng",
    ocr_min_chars: int = 30,
    dpi: int = 200,
) -> tuple[str, dict]:
    """Trích toàn bộ chữ từ bytes PDF.

    Trả về: (noi_dung_text, thong_ke)
    """
    if not pdf_bytes:
        return "", {"pages": 0, "ocr_pages": 0, "engine": "none"}

    # --- Ưu tiên 1: PyMuPDF (fitz) - nhanh, đọc text chuẩn + render ảnh OCR ---
    try:
        import fitz  # pymupdf
        from PIL import Image

        doc = fitz.open(stream=pdf_bytes, filetype="pdf")
        out_pages: list[str] = []
        ocr_pages = 0

        for idx, page in enumerate(doc, start=1):
            txt = (page.get_text("text") or "").strip()
            if len(txt) < ocr_min_chars:
                # Trang scan hoặc ít chữ -> render ảnh chạy OCR
                pix = page.get_pixmap(dpi=dpi)
                img = Image.open(io.BytesIO(pix.tobytes("png")))
                ocr_txt = _ocr_pil_image(img, lang=lang)
                if ocr_txt:
                    txt = ocr_txt
                    ocr_pages += 1
            out_pages.append(f"=== Trang {idx} ===\n{txt or '[Trang trống]'}")

        total_pages = len(doc)
        doc.close()
        return "\n\n".join(out_pages).strip(), {
            "pages": total_pages,
            "ocr_pages": ocr_pages,
            "engine": "pymupdf",
        }
    except ImportError:
        pass

    # --- Ưu tiên 2: pypdf (nhẹ, đọc tốt PDF có text layer) ---
    try:
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(pdf_bytes))
        out_pages = []
        for idx, page in enumerate(reader.pages, start=1):
            txt = (page.extract_text() or "").strip()
            out_pages.append(
                f"=== Trang {idx} ===\n{txt or '[Không có text layer — cài pymupdf để bật OCR tự động]'}"
            )
        return "\n\n".join(out_pages).strip(), {
            "pages": len(reader.pages),
            "ocr_pages": 0,
            "engine": "pypdf",
        }
    except ImportError as exc:
        raise RuntimeError(
            "Chưa cài thư viện đọc PDF. Hãy chạy: pip install pypdf pymupdf"
        ) from exc


def rip_pdf_to_txt(
    pdf_path: str | Path,
    out_txt_path: str | Path | None = None,
    *,
    lang: str = "vie+eng",
    ocr_min_chars: int = 30,
    dpi: int = 200,
) -> tuple[Path, dict]:
    """Đọc file PDF trên ổ đĩa và xuất ra file .txt UTF-8."""
    src = Path(pdf_path)
    if not src.exists():
        raise FileNotFoundError(f"Không tìm thấy file PDF: {src}")

    if out_txt_path is None:
        export_dir = Path("data") / "exports"
        export_dir.mkdir(parents=True, exist_ok=True)
        dst = export_dir / f"{src.stem}_rip.txt"
    else:
        dst = Path(out_txt_path)
        dst.parent.mkdir(parents=True, exist_ok=True)

    text, stats = rip_pdf_bytes_to_text(
        src.read_bytes(),
        lang=lang,
        ocr_min_chars=ocr_min_chars,
        dpi=dpi,
    )
    dst.write_text((text or "") + "\n", encoding="utf-8")
    stats["out_txt"] = str(dst)
    return dst, stats


def main() -> None:
    parser = argparse.ArgumentParser(description="Rip file PDF sang TXT (UTF-8)")
    parser.add_argument("pdf", help="Đường dẫn file .pdf đầu vào")
    parser.add_argument("out", nargs="?", default=None, help="Đường dẫn file .txt đầu ra (tùy chọn)")
    parser.add_argument("--lang", default="vie+eng", help="Ngôn ngữ Tesseract OCR (mặc định: vie+eng)")
    parser.add_argument("--dpi", type=int, default=200, help="DPI khi render trang scan để OCR")
    args = parser.parse_args()

    out_path, stats = rip_pdf_to_txt(args.pdf, args.out, lang=args.lang, dpi=args.dpi)
    print(
        f"[OK] Đã rip PDF -> {out_path} | engine={stats['engine']} | "
        f"pages={stats['pages']} | ocr_pages={stats['ocr_pages']}"
    )


if __name__ == "__main__":
    main()