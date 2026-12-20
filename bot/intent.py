# -*- coding: utf-8 -*-
"""Nhận diện ý định ngắn trong câu người dùng — không cần model.

Hai việc ở đây là hai lỗi người dùng phàn nàn nhiều nhất:
  1) "bảo nó xuất file .txt nội dung nó muốn làm thì nó lại xuất lời tôi nói"
     → export_request(): tách ĐÂU LÀ YÊU CẦU, đâu là VỎ CÂU LỆNH.
       "xuất file txt bài thơ về mẹ"  →  "bài thơ về mẹ"  (đem đi sinh nội dung)
       "xuất file txt"               →  ""               (lấy lại câu trả lời trước)
       "file txt là gì?"             →  None             (không phải lệnh xuất)
  2) "nhắc mình 20h30 họp" → timer_request() trả mốc giờ + nội dung, không cần
     model đoán (model 3b đoán giờ rất hay sai).

Hàm thuần, không DB, không mạng → test được bằng tests/test_intent.py.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

# ---------------------------------------------------------------- XUẤT FILE .txt

# động từ + (tối đa 25 ký tự) + danh từ file
_ACTION = (
    r"(?:xuất|xuat|export|lưu|luu|save|tạo|tao|create|viết|viet|write|soạn|soan|"
    r"chuyển|chuyen|đổi|doi|đưa|dua|ghi|cho|lấy|lay|"
    r"gửi|gui|导出|保存|生成|输出|发给)"
)
_FILE = r"(?:file|tệp|tep|tập\s+tin|tap\s+tin|txt|\.txt|văn\s+bản|van\s+ban|文本|文件)"
_EXPORT_RE = re.compile(rf"(?i){_ACTION}[^\n]{{0,25}}{_FILE}")

# câu hỏi thì KHÔNG phải lệnh xuất ("làm sao để xuất file txt?", "how to export...")
_QUESTION_RE = re.compile(
    r"(?i)(\?\s*$|^\s*(?:làm\s+sao|cách|làm\s+thế\s+nào|how|what|为什么|怎么)|"
    r"\b(?:là\s+gì|nghĩa\s+là|không\s+biết|có\s+phải)\b)"
)

# vỏ câu lệnh — bóc hết, còn lại mới là chủ đề người dùng muốn viết
_SHELL = [
    re.compile(r"(?i)\b(?:hãy|giúp|giùm|hộ|cho|của)\s+(?:mình|tôi|em|tớ|anh|chị|ta)\b"),
    re.compile(r"(?i)\b(?:giúp|giùm|hộ)\b"),
    re.compile(
        r"(?i)\b(?:xuất|xuat)\s+(?:ra\s+|thanh\s+|thành\s+|sang\s+)?"
        r"(?:file|tệp|tep|tập\s+tin|tap\s+tin)\s*(?:\.?txt|văn\s+bản|van\s+ban)?\b"
    ),
    re.compile(
        r"(?i)\b(?:tạo|tao|viết|viet|soạn|soan|lưu|luu|chuyển|chuyen|đổi|doi|đưa|dua|ghi)\s+"
        r"(?:ra\s+|thanh\s+|thành\s+|vào\s+|vao\s+)?(?:file|tệp|tep|tập\s+tin|tap\s+tin)\s*(?:\.?txt)?\b"
    ),
    re.compile(r"(?i)\b(?:file|tệp|tập\s+tin)\s*\.?txt\b"),
    re.compile(r"(?i)\b(?:nội\s+dung|noi\s+dung|văn\s+bản|van\s+ban)\s*(?:là|la|:)?\b"),
    re.compile(r"(?i)\b(?:rồi|và|nha|nhé|nhá|với|đi|luôn|sẵn|ạ|à)\b"),
    re.compile(r"(?i)\b(?:bằng|theo|sang)\s+(?:tiếng\s+)?(?:việt|anh|trung)\b"),
    re.compile(r"(?i)\bexport\s+(?:to|as|it\s+to)\b"),
]

# Từ chỉ là vỏ câu lệnh, cắt ở hai ĐẦU cụm (không cắt giữa, để không phá nội dung).
_STOP = {
    "file", "files", "tệp", "tep", "tập", "tin", "txt", ".txt", "text", "văn", "van",
    "bản", "ban", "xuất", "xuat", "export", "exports", "lưu", "luu", "save", "tạo", "tao",
    "create", "viết", "viet", "write", "soạn", "soan", "chuyển", "chuyen", "đổi", "doi",
    "đưa", "dua", "ghi", "ra", "thành", "thanh", "sang", "vào", "vao", "rồi", "roi",
    "và", "va", "nhé", "nhe", "nha", "nhá", "với", "voi", "đi", "di", "luôn", "luon",
    "sẵn", "san", "giúp", "giup", "giùm", "gium", "hộ", "ho", "về", "ve", "cho", "tôi",
    "toi", "mình", "minh", "em", "tớ", "to", "anh", "chị", "chi", "ạ", "a", "à",
    # KHÔNG đưa "nội"/"noi" vào đây: "Hà Nội" sẽ bị cắt cụt thành "Hà".
    # Cụm "nội dung" đã bị _SHELL bóc riêng ở trên.
    "dung", "the", "this", "that", "it", "to", "into", "as", "an", "my",
    "please", "document", "doc", "dạng", "dang", "đây", "day", "sau", "này", "nay",
    "xin", "giùm", "dùm", "với", "cái", "gửi", "gui", "giúp",
}

# "tin nhắn" là một từ ghép: nếu để _trim_shell cắt chữ "tin" thì chủ đề
# "tin nhắn xin lỗi khách hàng" sẽ thành "nhắn xin lỗi…". Khoá tạm lại.
_KEEP_BIGRAM = (("tin nhắn", "\x01"), ("tin nhan", "\x01"))

# Động từ mệnh lệnh nằm ngay ĐẦU chủ đề — model 3b thấy "viết ..." là có xu hướng
# chép lại cả câu. Bóc đi để chỉ còn phần "viết cái gì".
_LEAD_VERB = re.compile(
    r"(?i)^\s*(?:"
    r"(?:hãy|hay|giúp|giup|giùm|gium|hộ|ho)\s+"
    r"|(?:viết|viet|soạn|soan|tạo|tao|làm|lam|viết\s+giúp|viết\s+cho|cho\s+mình|"
    r"cho\s+tôi|write|compose|create)\s+"
    r")"
)

# "nội dung bạn muốn viết" / "tuỳ bạn" → người dùng muốn BOT tự chọn nội dung,
# không phải xuất lại câu họ vừa nói.
_FREE_TOPIC = re.compile(
    r"(?i)(?:"
    r"nội\s+dung\s+(?:mà\s+)?(?:bạn|ban|mày|may|nó|no|mình|minh|tôi|toi|cậu|cau)\s+"
    r"(?:muốn|muon|thích|thich|chọn|chon|viết|viet|tự\s+chọn|tu\s+chon)"
    r"|(?:bạn|ban)\s+(?:muốn|muon|thích|thich)\s+(?:viết|viet|làm|lam)\s+(?:gì|gi)"
    r"|(?:tuỳ|tùy|tuy)\s+(?:bạn|ban)"
    r"|(?:bạn|ban)\s+(?:tự|tu)\s+(?:chọn|chon)"
    r"|(?:gì|gi)\s+(?:cũng|cung)\s+(?:được|duoc)"
    r"|(?:anything|whatever)\s+you\s+(?:want|like)"
    r"|你(?:想|自己)?(?:写|选|定)"
    r")"
)

# Người dùng nói thẳng "đừng chép lại lời tôi" → phải ưu tiên sinh nội dung mới.
_NO_ECHO = re.compile(
    r"(?i)(?:đừng|dung|không|khong)\s+(?:chép|lặp|lap|nhắc|nhac|lại|gia)\s*"
    r"(?:lại\s+)?(?:câu|lời|loi|yêu\s+cầu|yeu\s+cau|tôi|toi|mình|minh)"
)


def _trim_shell(topic: str) -> str:
    """Cắt các từ vỏ ở hai đầu cụm từ, giữ nguyên phần giữa."""
    for pair, mark in _KEEP_BIGRAM:
        topic = topic.replace(pair, mark).replace(pair.title(), mark)
    toks = topic.split()
    while toks and toks[0].lower().strip(".,:;!?\"'") in _STOP:
        toks.pop(0)
    while toks and toks[-1].lower().strip(".,:;!?\"'") in _STOP:
        toks.pop()
    return " ".join(toks).replace("\x01", "tin nhắn")


# "xuất lại câu trả lời", "lấy câu trả lời vừa rồi ra file"
# Chỉ coi là "xuất lại cái vừa nói" khi có TỪ CHỈ ĐỊNH kèm theo.
# "tin nhắn xin lỗi khách hàng" là CHỦ ĐỀ, không phải chỉ về tin nhắn cũ.
_REUSE_RE = re.compile(
    r"(?i)(câu\s+trả\s+lời(?:\s+(?:vừa|nãy|trên|này|đó|ấy))?|"
    r"(?:đoạn|câu|tin\s+nhắn|nội\s+dung)\s+(?:vừa\s+rồi|vừa\s+nãy|lúc\s+nãy|"
    r"bên\s+trên|trên|này|đó|ấy|vừa\s+viết)|"
    r"the\s+above|your\s+answer|你刚才说的)"
)

# nội dung đặt trong ngoặc kép → chính nó, khỏi đoán
_QUOTED_BLOCK = re.compile(r"[\"“'‘]([^\"”'’]{3,})[\"”'’]")

# Chủ đề đặc biệt: "nội dung bạn muốn viết" → bot tự chọn nội dung.
FREE_TOPIC = "__free__"


def export_request(text: str) -> str | None:
    """Trả về chủ đề cần viết, "" nếu chỉ muốn xuất lại câu trả lời, None nếu không phải.

    Ví dụ:
      "viết bài thơ về mẹ rồi xuất file txt"  → "bài thơ về mẹ"
      "hãy viết bài văn tả cơn mưa rồi lưu thành file txt" → "bài văn tả cơn mưa"
      "xuất file txt"                          → ""
      "file txt là gì?"                        → None
      "xuất lại câu trả lời thành file txt"    → ""
      "xuất file txt nội dung bạn muốn viết"   → FREE_TOPIC
    """
    raw = (text or "").strip()
    if not raw or len(raw) > 1200:
        return None
    if not _EXPORT_RE.search(raw):
        return None
    if _QUESTION_RE.search(raw):
        return None

    quoted = _QUOTED_BLOCK.search(raw)
    # "xuất file txt" trơn / "xuất lại câu trả lời" → dùng lại câu trả lời trước
    if not quoted and _REUSE_RE.search(raw):
        return ""

    # "nội dung bạn muốn viết" / "tuỳ bạn" → người dùng muốn bot tự chọn
    if not quoted and _FREE_TOPIC.search(raw):
        return FREE_TOPIC

    topic = raw
    for pat in _SHELL:
        topic = pat.sub(" ", topic)
    topic = _NO_ECHO.sub(" ", topic)
    topic = re.sub(r"[.,;:!?]+", " ", topic)
    topic = re.sub(r"\s+", " ", topic).strip(" -–—:")

    # bóc lớp vỏ lặp lại: "hãy viết …" → "viết …" → nội dung
    for _ in range(3):
        before = topic
        topic = _LEAD_VERB.sub(" ", topic)
        topic = _trim_shell(topic)
        topic = re.sub(r"\s+", " ", topic).strip(" -–—:,.")
        if topic == before:
            break

    if quoted and len(topic) < 3:
        return quoted.group(1).strip()

    # còn ≤ 2 ký tự nghĩa là người dùng chỉ nói "xuất file txt" — không có chủ đề
    if len(topic) < 3:
        return ""

    if quoted:
        # có ngoặc kép thì ngoặc kép là nội dung chuẩn
        return quoted.group(1).strip()
    return topic


# ---------------------------------------------------------------- HẸN GIỜ / NHẮC

_TIMER_CUE = re.compile(r"(?i)\b(nhắc|nhac|hẹn|hen|remind|提醒|通知)\b")

_TODAY = r"(?:hôm\s+nay|nay|tối\s+nay|chiều\s+nay|sáng\s+nay|trưa\s+nay)"
_TOMORROW = r"(?:ngày\s+mai|mai|sáng\s+mai|chiều\s+mai|tối\s+mai|trưa\s+mai)"

_CLOCK = (
    r"\d{1,2}\s*(?:giờ|h(?![a-zà-ỹ])|:)\s*\d{0,2}(?:\s*phút)?"
)
_REL = (
    r"(?:sau\s+)?\d+\s*(?:phút|tiếng|giờ|ngày|tuần|"
    r"minutes?|mins?|hours?|days?|weeks?|p(?![a-zà-ỹ])|h(?![a-zà-ỹ]))"
)
_TIME_RE = re.compile(
    rf"(?i)({_CLOCK}|{_REL}|{_TOMORROW}\s*(?:lúc\s+|vao\s+|vào\s+)?(?:{_CLOCK})?|"
    rf"{_TODAY}\s*(?:lúc\s+|vào\s+)?(?:{_CLOCK})?|{_TOMORROW}|{_TODAY})"
)

_TZ = ZoneInfo("Asia/Ho_Chi_Minh")

_CONNECT = re.compile(
    r"(?i)^\s*(?:lúc|luc|vào|vao|đúng|dung|khoảng|tầm|giờ|rằng|rang|là|la|:|,|-|–|"
    r"để|de|về|ve|nhé|nha|nữa|nua)?\s*"
)


def _clock_to_spec(txt: str) -> str | None:
    """'20h30' / '20:30' / '7 giờ 30' / '8h' → 'HH:MM'."""
    m = re.fullmatch(
        r"(\d{1,2})\s*(?:giờ|h|:)\s*(?:rưỡi|(\d{0,2})(?:\s*phút)?)?",
        txt.strip(),
        re.I,
    )
    if not m:
        return None
    hh = int(m.group(1))
    mm = int(m.group(2) or 0)
    if "rưỡi" in txt.lower():
        mm = 30
    if hh > 23 or mm > 59:
        return None
    return f"{hh:02d}:{mm:02d}"


def _clock_in(txt: str) -> str | None:
    """Tìm mốc giờ nằm lẫn trong cụm: 'ngày mai lúc 8 giờ' → '08:00'."""
    m = re.search(_CLOCK, txt or "")
    if not m:
        return None
    return _clock_to_spec(m.group(0))


_REL_LEAD = re.compile(r"(?i)(?:^|\b)(?:sau|in|after|trong|nữa|nua)\b")
_REL_UNIT = re.compile(
    r"(?i)^\s*\d+\s*(?:phút|tiếng|p(?![a-zà-ỹ])|minutes?|mins?|hours?|ngày|days?|tuần|weeks?)"
)


def _with_day(day_word: str, clock: str | None) -> str | None:
    """Ghép 'mai' + '20:30' → ISO ngày mai, không có giờ thì lấy mốc hợp lý."""
    now = datetime.now(_TZ)
    low = day_word.lower()
    if "mai" in low:
        base = now + timedelta(days=1)
    else:
        base = now
    default_h = 9
    if "sáng" in low:
        default_h = 8
    elif "chiều" in low:
        default_h = 14
    elif "tối" in low or "trưa" in low:
        default_h = 20
    if clock:
        hh, mm = (int(x) for x in clock.split(":"))
        dt = base.replace(hour=hh, minute=mm, second=0, microsecond=0)
    else:
        dt = base.replace(hour=default_h, minute=0, second=0, microsecond=0)
    if dt <= now:
        dt += timedelta(days=1)
    return dt.strftime("%Y-%m-%d %H:%M")


def _apply_daypart(clock: str, hint: str) -> str:
    """'3 giờ chiều' → 15:00 · '7 giờ sáng' → 07:00 · '8 giờ tối' → 20:00."""
    hh, mm = (int(x) for x in clock.split(":"))
    low = (hint or "").lower()
    has = ("chiều" in low or "chieu" in low or "tối" in low or "toi" in low
           or "đêm" in low or "dem" in low)
    if has and 0 < hh < 12:
        hh += 12
    elif hh == 12 and ("sáng" in low or "sang" in low or "đêm" in low or "dem" in low):
        hh = 0
    return f"{hh:02d}:{mm:02d}"


_DAYPART = re.compile(r"(?i)(sáng|sang|chiều|chieu|tối|toi|trưa|trua|đêm|dem)")


def timer_request(text: str) -> dict | None:
    """Nhận câu hẹn giờ tiếng Việt/Anh/Trung → {'when': mốc, 'text': nội dung}.

    'nhắc mình 20h30 họp với khách' → {'when': '20:30', 'text': 'họp với khách'}
    'nhắc tôi sau 30 phút uống thuốc' → {'when': 'sau 30 phút', 'text': 'uống thuốc'}
    Không rõ giờ → None (để model hỏi lại, không đoán bừa).
    """
    raw = (text or "").strip()
    if not raw or len(raw) > 500:
        return None
    if not _TIMER_CUE.search(raw):
        return None

    m = _TIME_RE.search(raw)
    if not m:
        return None

    time_txt = m.group(1).strip()
    rest = (raw[: m.start()] + " " + raw[m.end():]).strip()

    # phần "buổi" có thể nằm ngay sau mốc giờ ("3 giờ chiều") nên nhìn rộng ra 12 ký tự
    hint = raw[m.start(): m.end() + 12]

    when: str | None = None
    relative = bool(_REL_LEAD.search(time_txt) or _REL_UNIT.match(time_txt))
    clock = None if relative else (_clock_to_spec(time_txt) or _clock_in(time_txt))
    if clock:
        clock = _apply_daypart(clock, hint)
        if re.search(r"(?i)\b(?:mai|nay)\b|ngày\s+mai|hôm\s+nay", time_txt):
            when = _with_day(time_txt, clock)
        else:
            when = clock
    elif re.search(r"(?i)\d+\s*(?:phút|p|tiếng|giờ|h|ngày|tuần|minutes?|mins?|hours?|days?|weeks?)", time_txt):
        when = re.sub(r"\s+", " ", time_txt).strip()
        if when.lower().startswith("sau "):
            when = when[4:].strip()
    elif re.search(r"(?i)mai|nay|sáng|chiều|tối|trưa|đêm", time_txt):
        when = _with_day(time_txt, None)

    if not when:
        return None

    # bóc phần đệm ở hai đầu để lấy nội dung việc cần nhắc
    body = re.sub(r"^[\s/]+", " ", rest)
    # bóc lớp vỏ ngoài trước ("nhắc", "hẹn"), rồi đại từ, rồi từ nối — lặp để
    # "nhắc mình 20h30 họp" ra đúng "họp", không còn sót "mình".
    for _ in range(3):
        before = body
        body = re.sub(r"(?i)^\s*(?:nhắc|nhac|hẹn|hen|remind|提醒|通知)\b", " ", body)
        body = re.sub(
            r"(?i)^\s*(?:giúp\s+|cho\s+)?(?:mình|minh|tôi|toi|em|tớ|to|anh|chị|chi|ta|you|me)\b",
            " ",
            body,
        )
        body = _CONNECT.sub(" ", body).strip()
        body = re.sub(r"(?i)^\s*(?:in\s+|at\s+|to\s+|on\s+|please\s+)", " ", body)
        if body == before:
            break
    body = re.sub(r"(?i)\s*\b(?:nhé|nha|nhá|nhớ|nho)\b\s*", " ", body)
    body = _DAYPART.sub(" ", body)
    body = re.sub(r"(?i)\b(?:lúc|luc|vào|vao|rồi|roi|đi|nữa|nua)\b", " ", body)
    body = re.sub(r"\s+", " ", body).strip(" ,.-–:")

    if len(body) < 2:
        return None
    return {"when": when, "text": body[:300]}
