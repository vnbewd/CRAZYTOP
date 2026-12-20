"""Xuất văn bản ra file .txt — chỗ sửa LỖI "bảo xuất file thì nó xin lỗi".

Lỗi cũ: người dùng nhắn "viết cho mình bài X rồi xuất file .txt" → model trả về
"Xin lỗi, mình không thể tạo file..." (nó tưởng mình phải tạo file nên từ chối),
trong khi việc tạo file là của CODE, không phải của model.

Cách sửa 3 lớp:
  L1  Prompt: chèn khối EXPORT MODE (app/pipeline.py) — model chỉ viết nội dung.
  L2  Dọn dẹp: bỏ ``` , bỏ "Dưới đây là…", bỏ lời chào cuối.
  L3  Hậu kiểm: nếu câu trả lời vẫn là lời xin lỗi/từ chối → gọi lại 1 lần với
      prompt tối giản rồi lấy bản dài hơn. Không bao giờ gửi file chứa câu xin lỗi.

Toàn bộ hàm ở đây là hàm thuần (không DB, không mạng) trừ `regen()`.
"""
from __future__ import annotations

import re
import sys
import unicodedata
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# Câu xin lỗi / từ chối — dấu hiệu model hiểu sai yêu cầu
_REFUSAL = re.compile(
    r"("
    r"xin\s+lỗi|rất\s+tiếc|thành\s+thật|"
    r"(mình|tôi|em|tớ)\s+không\s+thể|"
    r"không\s+thể\s+(giúp|viết|tạo|xuất|hỗ\s+trợ|làm)|"
    r"không\s+(tạo|xuất|viết)\s+được|"
    r"i\s*(?:'|’)?m\s+sorry|i\s+can(?:'|’)?t|i\s+cannot|unable\s+to|as\s+an\s+ai|"
    r"不好意思|抱歉|我无法|我不能"
    r")",
    re.IGNORECASE,
)

# Dòng mào đầu kiểu "Dưới đây là…" — bỏ đi, file phải bắt đầu bằng nội dung
_PREAMBLE = re.compile(
    r"^\s*(?:"
    r"dưới\s+đây\s+là|đây\s+là|sau\s+đây\s+là|"
    r"(?:mình|tôi|em)\s+đã\s+(?:tạo|viết|xuất|soạn)|"
    r"(?:mình|tôi|em)\s+(?:gửi|đính\s+kèm)|"
    r"bạn\s+có\s+thể\s+(?:tải|xem|mở|sao\s+chép)|"
    r"file\s+(?:txt|đính\s+kèm|văn\s+bản)|"
    r"here\s+(?:is|are)|below\s+is|sure[,!]"
    r")\b[^\n]*\n",
    re.IGNORECASE,
)

# Dòng kết kiểu "Bạn có thể chỉnh sửa…" — bỏ
_TAIL = re.compile(
    r"^\s*(?:bạn\s+có\s+thể|nếu\s+bạn\s+(?:cần|có)|nếu\s+cần|"
    r"hãy\s+cho\s+(?:mình|tôi)\s+biết|cho\s+(?:mình|tôi)\s+biết\s+nếu|"
    r"let\s+me\s+know|feel\s+free\s+to)\b.*$",
    re.IGNORECASE,
)

_BAD_CHARS = re.compile(r'[\\/:*?"<>|\x00-\x1f]')
_HTML_TAG = re.compile(r"</?[a-zA-Z][^>\n]{0,80}>")


def clean_text(raw: str) -> str:
    """Bóc vỏ markdown/lời chào, trả về nội dung tài liệu sạch."""
    s = (raw or "").replace("\r\n", "\n").replace("\r", "\n").strip()

    # bỏ ``` ... ``` (cả khi model bọc cả bài)
    if s.startswith("```"):
        s = re.sub(r"^```[a-zA-Z0-9_-]*\n?", "", s)
        s = re.sub(r"\n?```\s*$", "", s)
    s = s.strip()

    # bỏ tối đa 3 dòng mào đầu
    for _ in range(3):
        new = _PREAMBLE.sub("", s, count=1)
        if new == s:
            break
        s = new.strip()

    # bỏ dòng kết xã giao ở cuối (tối đa 3 dòng)
    lines = s.split("\n")
    for _ in range(3):
        if lines and _TAIL.match(lines[-1].strip()):
            lines.pop()
            while lines and not lines[-1].strip():
                lines.pop()
        else:
            break
    s = "\n".join(lines).strip()

    # tag HTML (model hay trả <b>…</b> vì đang chat Telegram) → bỏ
    s = _HTML_TAG.sub("", s)
    s = s.replace("&nbsp;", " ").replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")

    # markdown nhẹ → text thuần (file .txt không render ** **)
    s = re.sub(r"^#{1,6}\s*", "", s, flags=re.MULTILINE)
    s = re.sub(r"\*\*(.+?)\*\*", r"\1", s)
    s = re.sub(r"(?<!\*)\*(?!\s)(.+?)(?<!\s)\*(?!\*)", r"\1", s)
    s = re.sub(r"`([^`\n]+)`", r"\1", s)
    s = re.sub(r"[ \t]+\n", "\n", s)
    s = re.sub(r"\n[ \t]+", "\n", s)
    s = re.sub(r"\n{3,}", "\n\n", s)
    return s.strip()


def looks_like_refusal(text: str) -> bool:
    """Câu trả lời có phải lời xin lỗi/từ chối thay vì nội dung không?"""
    t = (text or "").strip()
    if len(t) < 20:
        return True
    head = t[:400]
    if _REFUSAL.search(head) and len(t) < 900:
        return True
    # toàn câu xin lỗi dù dài (model lải nhải giải thích)
    if _REFUSAL.search(head) and t.count("\n") < 3 and len(t) < 400:
        return True
    return False


def slugify(name: str, *, fallback: str = "tai-lieu", maxlen: int = 60) -> str:
    """Tên file an toàn, giữ dấu tiếng Việt (Telegram hiển thị tốt)."""
    s = (name or "").strip().strip(" \t\"'`“”‘’")
    s = _BAD_CHARS.sub(" ", s)
    s = re.sub(r"\s+", "-", s).strip("-._")
    s = unicodedata.normalize("NFC", s)
    if len(s) > maxlen:
        s = s[:maxlen].rstrip("-._")
    return s or fallback


_QUOTED = re.compile(r"[\"“'‘]([^\"”'’\n]{2,80})[\"”'’]")
_NAME_HINT = re.compile(
    r"(?:tên\s+file|đặt\s+tên|file\s+tên|name\s+(?:it|the\s+file)|gọi\s+là)\s*[:=]?\s*([^\n,.;]{2,60})",
    re.IGNORECASE,
)


def filename_from_request(question: str, *, fallback: str = "tai-lieu") -> str:
    """Đoán tên file từ yêu cầu: ưu tiên tên trong ngoặc kép, rồi 'tên file …'."""
    q = (question or "").replace("\n", " ")
    m = _NAME_HINT.search(q)
    if m:
        return slugify(m.group(1), fallback=fallback)
    m = _QUOTED.search(q)
    if m and len(m.group(1).split()) <= 8:
        return slugify(m.group(1), fallback=fallback)
    # bỏ các cụm mệnh lệnh để lấy chủ đề
    topic = re.sub(
        r"(?i)\b(xuất|tạo|viết|soạn|lưu|ra|cho\s+(?:mình|tôi)|file|\.txt|"
        r"giúp\s+(?:mình|tôi)|hãy|và|rồi|thành)\b",
        " ",
        q,
    )
    words = [w for w in re.split(r"\s+", topic) if w.strip()]
    tail_junk = {"txt", ".txt", "file", "files", "văn", "van", "bản", "ban", "tệp", "tep",
                 "text", "document", "đoạn", "doan"}
    while words and words[-1].lower() in tail_junk:
        words.pop()
    while words and words[0].lower() in tail_junk:
        words.pop(0)
    return slugify(" ".join(words[:8]), fallback=fallback)


# ------------------------------------------------- LỚP CHỐNG "NÓ XUẤT LỜI TÔI"

def _norm(text: str) -> str:
    """Chuẩn hoá để so chữ: bỏ dấu, bỏ hoa/thường, bỏ dấu câu, gộp khoảng trắng."""
    s = unicodedata.normalize("NFD", (text or "").lower())
    s = "".join(ch for ch in s if unicodedata.category(ch) != "Mn")
    s = s.replace("đ", "d").replace("Ä‘", "d")
    s = re.sub(r"[^a-z0-9\s]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def looks_like_echo(request: str, content: str) -> bool:
    """Nội dung có phải là CHÍNH CÂU NGƯỜI DÙNG VIẾT (model chép lại) không?

    Đây là lỗi người dùng phàn nàn: bảo "xuất file txt nội dung bạn muốn viết"
    → model trả lại y nguyên câu họ vừa gõ. Câu yêu cầu không phải tài liệu.
    """
    req, con = _norm(request), _norm(content)
    if len(req) < 8 or not con:
        return False
    if con.startswith(req):
        return True
    pos = con.find(req)
    if pos != -1 and len(con) <= len(req) * 2 + 40:
        return True
    rt = req.split()
    if len(rt) < 4:
        return False
    head = con[: len(req) + 24].split()
    lcp = 0
    while lcp < min(len(rt), len(head)) and rt[lcp] == head[lcp]:
        lcp += 1
    if lcp >= max(4, int(len(rt) * 0.8)):
        return True
    # nhiều cụm con liên tiếp của yêu cầu xuất hiện trong câu trả lời
    hit = sum(1 for w in rt if len(w) > 2 and w in con)
    if hit >= max(4, int(len(rt) * 0.9)) and len(con) <= len(req) * 3:
        return True
    # model viết "Đây là nội dung bạn muốn viết:" rồi chép lại đúng câu đó
    body = strip_echo_head(request, content)
    if body != content:
        return not _norm(body) or _norm(body) in req
    return False


def _restates_request(req_norm: str, line: str) -> bool:
    """Dòng này có phải CHỈ là câu yêu cầu (hoặc mào đầu chép lại yêu cầu) không?

    Bắt được cả kiểu model viết "Đây là nội dung bạn muốn viết:" rồi mới tới
    tài liệu — dòng đó không phải nội dung, phải bỏ.
    """
    ln = _norm(line)
    if not ln or not req_norm:
        return False
    if ln in req_norm or req_norm.startswith(ln):
        return True
    if len(ln) > len(req_norm) * 1.6:
        return False
    rset = set(req_norm.split())
    toks = [w for w in ln.split() if len(w) > 1]
    if len(toks) < 3:
        return False
    hit = sum(1 for w in toks if w in rset)
    return hit >= max(3, int(len(toks) * 0.7))


def strip_echo_head(request: str, content: str) -> str:
    """Bỏ mấy dòng đầu nếu chính chúng là câu yêu cầu bị chép lại."""
    req = _norm(request)
    if not req:
        return content
    lines = (content or "").split("\n")
    dropped = 0
    while lines and dropped < 3:
        first = lines[0].strip()
        if first and _restates_request(req, first):
            lines.pop(0)
            dropped += 1
            while lines and not lines[0].strip():
                lines.pop(0)
        else:
            break
    return "\n".join(lines).strip() if dropped else content


def build_prompts(topic: str, lang: str = "vi") -> list[str]:
    """Các biến thể prompt gửi model, xếp từ sát ý nhất tới rộng nhất."""
    vi = lang == "vi"
    en = lang == "en"
    t = (topic or "").strip()
    if not t:
        if vi:
            return ["Viết một bài ngắn hữu ích cho người đọc Việt Nam, tự chọn chủ đề phù hợp."]
        if en:
            return ["Write a short, useful article; pick a fitting topic yourself."]
        return ["写一篇简短实用的文章，主题自选。"]
    if vi:
        return [
            t,
            f"Viết một tài liệu hoàn chỉnh về: {t}",
            f"Chủ đề: {t}. Viết nội dung chi tiết (mở bài, các phần chính, kết bài). "
            f"Không nhắc lại yêu cầu, không chào hỏi.",
        ]
    if en:
        return [
            t,
            f"Write a complete document about: {t}",
            f"Topic: {t}. Write detailed content (intro, main sections, conclusion). "
            f"Do not repeat the request, no greeting.",
        ]
    return [
        t,
        f"写一份关于以下主题的完整文档：{t}",
        f"主题：{t}。写出详细内容（开头、主体、结尾），不要复述要求，不要寒暄。",
    ]


def write_txt(text: str, name_hint: str, out_dir: Path | str) -> Path:
    """Ghi file .txt (UTF-8, có BOM để Windows Notepad không lỗi font)."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    base = slugify(name_hint)
    if base.lower().endswith(".txt"):
        base = base[:-4].rstrip("-._") or "tai-lieu"
    path = out / f"{base}.txt"
    n = 1
    while path.exists():
        n += 1
        path = out / f"{base}-{n}.txt"
    path.write_text((text or "").strip() + "\n", encoding="utf-8-sig")
    return path


async def regen(question: str, lang: str = "vi") -> str:
    """Gọi lại model với prompt tối giản, KHÔNG tool, để lấy đúng nội dung tài liệu."""
    from app.brain import brain
    from app.pipeline import EXPORT_BLOCK

    system = (
        "Bạn là máy sinh văn bản. Nhiệm vụ: viết RA nội dung tài liệu được yêu cầu.\n"
        "TUYỆT ĐỐI KHÔNG chép lại câu yêu cầu của người dùng.\n"
        "Không chào hỏi, không xin lỗi, không hỏi lại, không giải thích, không markdown.\n"
        "Dòng đầu tiên là nội dung. Viết đầy đủ, chi tiết.\n"
        f"Ngôn ngữ: {'Tiếng Việt' if lang == 'vi' else ('English' if lang == 'en' else '中文')}.\n\n"
        + EXPORT_BLOCK
    )
    messages = [
        {"role": "system", "content": system},
        {"role": "user", "content": (question or "").strip()},
    ]
    try:
        msg = await brain.complete(messages, model_hint=None, tool_specs=None)
        return (msg.get("content") or "").strip()
    except Exception:  # noqa: BLE001 — thà trả bản cũ còn hơn ném lỗi
        return ""


async def export_text(
    question: str,
    answer: str,
    *,
    lang: str = "vi",
    topic: str | None = None,
    name_hint: str | None = None,
    out_dir: Path | str | None = None,
) -> tuple[Path, str, bool]:
    """Chuẩn hoá nội dung rồi ghi file .txt.

    Trả về (đường_dẫn, nội_dung_đã_dọn, có_phải_gọi_lại).

    Vì sao phải thử lại: model 3b/7b rất hay trả "Xin lỗi, mình không thể tạo file"
    đúng lúc người dùng yêu cầu xuất file. Gửi nguyên câu đó cho người dùng là lỗi
    nặng nhất mà bản 3.1 từng mắc.
    """
    text = clean_text(answer)
    retried = False
    req = (topic if topic is not None else question) or ""
    if req == "__free__":  # người dùng muốn bot tự chọn nội dung
        req = ""
    if req:
        # bỏ dòng mào đầu chép lại yêu cầu ("Đây là nội dung bạn muốn viết:")
        trimmed = clean_text(strip_echo_head(req, text))
        if trimmed:
            text = trimmed

    # L3a: model từ chối → gọi lại
    if looks_like_refusal(text):
        retried = True
        alt = clean_text(await regen(req or question, lang=lang))
        if alt and not looks_like_refusal(alt) and len(alt) >= len(text):
            text = alt
        elif alt and len(alt) > len(text) * 2 and not looks_like_refusal(alt):
            text = alt

    # L3b: model chép lại lời người dùng → viết lại đúng chủ đề
    if req and looks_like_echo(req, text):
        retried = True
        for prompt in build_prompts(req, lang)[:3]:
            alt = clean_text(await regen(prompt, lang=lang))
            if alt and not looks_like_refusal(alt) and not looks_like_echo(req, alt):
                text = alt
                break
        else:
            stripped = clean_text(strip_echo_head(req, text))
            if stripped and not looks_like_echo(req, stripped):
                text = stripped

    if not text:
        text = clean_text(question)

    base = out_dir or Path("./exports")
    path = write_txt(text, name_hint or filename_from_request(question), base)
    return path, text, retried
