# -*- coding: utf-8 -*-
"""Toàn bộ handler của bot: menu 3 tầng, đa ngôn ngữ 3 tiếng, quản nhóm, AI.

7 chỗ đổi tiếng (đã xử lý ở đây):
  1 nút bấm           → keyboards.py (mọi hàm nhận lang)
  2 nội dung tin       → _render_* dùng t(lang, ...)
  3 toast              → answer_callback_query(t(lang, ...))
  4 thông báo lỗi      → err.*
  5 /start /help       → cmd_start / cmd_help
  6 câu trả lời AI     → gửi lang xuống server, server khoá trong system prompt
  7 menu trong nhóm    → ctx_lang() lấy groups.lang, không lấy users.lang

Tối ưu thêm:
  - Gom batch media_group_id (1.5s) khi gửi nhiều ảnh hoặc nhiều file cùng lúc
    → ghép thành 1 prompt duy nhất, không bị kẹt "Chậm chút đã, Ta còn đang trả lời câu trước".
  - OCR đa ngôn ngữ có chọn lọc + tiền xử lý ảnh (resize/grayscale) + tự nhận diện tesseract.exe trên Windows.
  - Tạo ảnh qua lệnh /draw hoặc /image (dùng Pollinations.ai).
  - Xuất file .txt qua lệnh /export_txt và xuất script nap.py qua lệnh /export_nap.
"""
from __future__ import annotations

import io
import logging
import os
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
import zipfile
from collections import defaultdict, deque
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# Bộ dọn văn bản dùng chung với não: bóc ``` / "Dưới đây là…" / câu xin lỗi.
# Không import app.brain để bot vẫn chạy khi model chết.
from app import exporter as textx  # noqa: E402

from telebot import TeleBot
from telebot.types import CallbackQuery, Message

from . import agent_api, ai, config, intent, keyboards as kbd, live, mailhub_cmds, repo, teach
from .i18n import detect, lang_name, t

log = logging.getLogger(__name__)

ME = None                 # set trong register()


def me_username() -> str:
    """Username bot de dung link moi. KHONG duoc crash neu get_me() loi."""
    if ME is not None and getattr(ME, "username", None):
        return ME.username
    return config.BOT_USERNAME or "CrazyTopBot"


def invite_link(uid: int) -> str:
    return "https://t.me/" + me_username() + "?start=ref_" + str(uid)


_last_call: dict[int, float] = {}
_admin_cache: dict[tuple[int, int], tuple[float, bool]] = {}
_spam: dict[tuple[int, int], deque] = defaultdict(deque)

# Bộ đệm gom album / chùm file (media_group_id)
_mg_lock = threading.Lock()
_mg_buffers: dict[str, dict] = {}
_MG_WAIT_SECONDS = 1.5
_MG_MAX_ITEMS = 8
_TEXT_EXTS = {
    ".md", ".txt", ".py", ".js", ".ts", ".json", ".yaml", ".yml",
    ".toml", ".ini", ".cfg", ".env", ".csv", ".log", ".sh", ".bat", ".ps1",
}

NAP_SCRIPT_PY = '''#!/usr/bin/env python3
"""Nap file .txt vao bo nho CRAZYTOP qua endpoint /memory/add."""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path


def split_chunks(text: str, max_chars: int = 1200) -> list[str]:
    blocks = [b.strip() for b in text.replace("\\r\\n", "\\n").split("\\n\\n") if b.strip()]
    chunks: list[str] = []
    buf = ""
    for b in blocks:
        if len(b) > max_chars:
            if buf:
                chunks.append(buf)
                buf = ""
            for i in range(0, len(b), max_chars):
                chunks.append(b[i : i + max_chars])
            continue
        candidate = f"{buf}\\n\\n{b}" if buf else b
        if len(candidate) <= max_chars:
            buf = candidate
        else:
            chunks.append(buf)
            buf = b
    if buf:
        chunks.append(buf)
    return chunks


def main() -> int:
    parser = argparse.ArgumentParser(description="Nap file .txt cho CRAZYTOP")
    parser.add_argument("file", help="Duong dan file .txt (vi du: 1.txt)")
    parser.add_argument(
        "--api-url",
        default=os.getenv("CRAZYTOP_API_URL", "http://127.0.0.1:8100"),
        help="Dia chi API FastAPI (mac dinh: http://127.0.0.1:8100)",
    )
    parser.add_argument(
        "--token",
        default=os.getenv("CRAZYTOP_TOKEN", ""),
        help="CRAZYTOP_TOKEN (KHONG phai token bot Telegram)",
    )
    parser.add_argument("--user-id", type=int, default=1, help="User ID (mac dinh: 1)")
    parser.add_argument("--kind", default="note", help="Loai ban ghi (mac dinh: note)")
    parser.add_argument("--max-chars", type=int, default=1200, help="Do dai toi da moi manh")
    args = parser.parse_args()

    src = Path(args.file)
    if not src.exists():
        print(f"[LOI] Khong tim thay file: {src}", file=sys.stderr)
        return 1

    raw = src.read_text(encoding="utf-8", errors="replace").strip()
    if not raw:
        print("[LOI] File rong.", file=sys.stderr)
        return 1

    chunks = split_chunks(raw, max_chars=max_chars)
    base_url = args.api_url.rstrip("/")
    endpoint = f"{base_url}/memory/add"
    headers = {"Content-Type": "application/json"}
    if args.token:
        headers["Authorization"] = f"Bearer {args.token}"

    ok_count = 0
    for idx, part in enumerate(chunks, start=1):
        payload = {
            "user_id": args.user_id,
            "kind": args.kind,
            "text": part,
            "source": src.name,
        }
        req = urllib.request.Request(
            endpoint,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                body = resp.read().decode("utf-8", errors="replace")
                print(f"[OK] #{idx}/{len(chunks)} -> {body}")
                ok_count += 1
        except urllib.error.HTTPError as e:
            err_body = e.read().decode("utf-8", errors="replace")
            print(f"[LOI /memory/add {e.code}] #{idx}/{len(chunks)} -> {err_body}", file=sys.stderr)
        except Exception as e:  # noqa: BLE001
            print(f"[LOI] #{idx}/{len(chunks)} -> {e}", file=sys.stderr)

    print(f"Hoan tat: {ok_count}/{len(chunks)} manh thanh cong.")
    return 0 if ok_count == len(chunks) else 2


if __name__ == "__main__":
    raise SystemExit(main())
'''


# ---------------------------------------------------------------- helpers

def esc(s: str) -> str:
    """Escape Markdown legacy — tên người hay có _ * ` [ làm vỡ tin nhắn."""
    return str(s or "").replace("_", "\\_").replace("*", "\\*").replace("`", "\\`").replace("[", "\\[")


def u_lang(uid: int) -> str:
    return repo.get_user_lang(uid) or "vi"


def ctx_lang(chat_id: int, uid: int, is_group: bool) -> str:
    """Trong nhóm → ngôn ngữ CỦA NHÓM. Chat riêng → của người dùng."""
    return repo.get_group_lang(chat_id) if is_group else u_lang(uid)


def is_group(message_or_call) -> bool:
    chat = message_or_call.chat if hasattr(message_or_call, "chat") else message_or_call.message.chat
    return chat.type in ("group", "supergroup")


def tg_admin(bot: TeleBot, chat_id: int, uid: int) -> bool:
    key = (chat_id, uid)
    hit = _admin_cache.get(key)
    if hit and time.time() - hit[0] < 60:
        return hit[1]
    try:
        member = bot.get_chat_member(chat_id, uid)
        ok = member.status in ("administrator", "creator")
    except Exception:  # noqa: BLE001
        ok = False
    _admin_cache[key] = (time.time(), ok)
    return ok


def rate_ok(uid: int) -> bool:
    now = time.time()
    last = _last_call.get(uid, 0)
    if now - last < config.RATE_LIMIT_SECONDS:
        return False
    _last_call[uid] = now
    return True


def split_text(text: str, limit: int = 4000) -> list[str]:
    """Chia tin nhắn ≤ limit. Cắt theo dòng, dòng nào quá dài thì cắt theo ký tự."""
    text = text or ""
    if len(text) <= limit:
        return [text]
    out: list[str] = []
    buf = ""
    for line in text.splitlines(True):
        while len(line) > limit:          # 1 dòng dài 9000 ký tự (JSON, code minify)
            if buf:
                out.append(buf)
                buf = ""
            out.append(line[:limit])
            line = line[limit:]
        if len(buf) + len(line) > limit:
            out.append(buf)
            buf = ""
        buf += line
    if buf:
        out.append(buf)
    return out or [""]


def send_long(bot: TeleBot, chat_id: int, text: str, reply_markup=None, lang: str = "vi") -> None:
    chunks = split_text(text)
    for i, chunk in enumerate(chunks):
        markup = reply_markup if i == len(chunks) - 1 else None
        try:
            bot.send_message(chat_id, chunk, reply_markup=markup, parse_mode="Markdown")
        except Exception:  # noqa: BLE001 — Markdown vỡ (số liệu có _ * ) → gửi plain
            bot.send_message(chat_id, chunk, reply_markup=markup)


def _send_txt_file(
    bot: TeleBot,
    chat_id: int,
    filename: str,
    content: str,
    caption: str = "",
    reply_to_id: int | None = None,
) -> None:
    """Ghi nội dung ra file .txt UTF-8 rồi gửi qua Telegram."""
    safe_name = "".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in (filename or "export.txt"))
    if not safe_name.lower().endswith(".txt"):
        safe_name += ".txt"

    export_dir = Path("data/exports")
    export_dir.mkdir(parents=True, exist_ok=True)
    out_path = export_dir / f"{int(time.time())}_{safe_name}"

    try:
        out_path.write_text(content or "", encoding="utf-8")
        with out_path.open("rb") as fp:
            bot.send_document(
                chat_id,
                fp,
                visible_file_name=safe_name,
                caption=caption[:1024] if caption else None,
                reply_to_message_id=reply_to_id,
            )
    finally:
        try:
            if out_path.exists():
                out_path.unlink()
        except Exception:  # noqa: BLE001
            pass


# ------------------------------------------------------- XUẤT FILE .txt (v3.3)

def _charge_turn(bot: TeleBot, m: Message, lang: str) -> bool:
    """Trừ điểm + chống spam cho một lượt có gọi não (xuất file / hẹn giờ)."""
    uid = m.from_user.id
    if not rate_ok(uid):
        bot.reply_to(m, t(lang, "toast.too_fast"))
        return False
    if not repo.spend(uid, config.COST_PER_MESSAGE):
        bot.reply_to(m, t(lang, "toast.not_enough_points"))
        return False
    repo.bump_msg_count(uid)
    return True


def _ask_export_content(uid: int, chat_id: int, lang: str, req: str, user_name: str = "") -> str:
    """Gọi não ở chế độ export để lấy ĐÚNG nội dung tài liệu (không phải lời đáp).

    Hai lỗi phải chặn ở đây (người dùng phàn nàn trực tiếp):
      1. model xin lỗi/từ chối → thử prompt khác;
      2. model CHÉP LẠI câu người dùng ("xuất file txt nội dung bạn muốn viết")
         → không phải tài liệu, thử prompt chủ đề rõ hơn, cùng lắm thì bỏ dòng chép.
    """
    topic = (req or "").strip()
    if topic == intent.FREE_TOPIC:  # "nội dung bạn muốn viết" → bot tự chọn
        topic = ""
    strict = (
        "CHỈ viết nội dung tài liệu. Không chào, không xin lỗi, không hỏi lại, "
        "không nhắc lại yêu cầu, không markdown. Dòng đầu là nội dung."
    )
    echo_body = ""
    for prompt in textx.build_prompts(topic, lang)[:3]:
        for ctx in ("", strict):
            res = ai.chat(
                user_id=uid,
                text=prompt,
                lang=lang,
                user_name=user_name,
                history=[],
                mode="export",
                context=ctx,
                chat_id=chat_id,
            )
            if not res.get("ok"):
                continue
            body = textx.clean_text(res.get("answer") or "")
            if not body or textx.looks_like_refusal(body):
                continue
            if topic and textx.looks_like_echo(topic, body):
                echo_body = echo_body or body
                continue
            if len(body) >= 20:
                return body
    # mọi lần đều chép lại yêu cầu → bỏ phần chép, giữ phần nội dung thật (nếu có)
    if topic and echo_body:
        stripped = textx.strip_echo_head(topic, echo_body)
        if stripped and not textx.looks_like_refusal(stripped) and len(stripped) >= 20:
            return stripped
    return ""


def _export_flow(
    bot: TeleBot,
    m: Message,
    lang: str,
    grp: bool,
    req: str = "",
    raw: str | None = None,
    *,
    charged: bool = False,
) -> None:
    """Xuất .txt đúng thứ người dùng muốn.

    - `raw` có sẵn (reply vào 1 tin) → xuất nguyên văn tin đó.
    - `req` = chủ đề ("bài thơ về mẹ") → nhờ não VIẾT nội dung rồi xuất.
    - `req` = "" → lấy câu trả lời gần nhất; nếu câu đó là câu hỏi/xin lỗi thì
      sinh lại từ câu hỏi trước đó của người dùng.
    """
    uid = m.from_user.id
    chat_id = m.chat.id
    hist = repo.history(uid, limit=10) if not grp else []

    if raw is None and not req:
        last_a, last_q = "", ""
        for item in reversed(hist):
            role = item.get("role")
            content = (item.get("content") or "").strip()
            if not content:
                continue
            if role == "assistant" and not last_a:
                last_a = content
            elif role == "user" and not last_q:
                last_q = content
            if last_a and last_q:
                break
        cleaned_last = textx.clean_text(last_a) if last_a else ""
        if cleaned_last and len(cleaned_last) >= 60 and not textx.looks_like_refusal(cleaned_last):
            raw = last_a
        elif last_q:
            req = last_q
        elif last_a:
            raw = last_a

    if raw is None and req:
        if not charged and not _charge_turn(bot, m, lang):
            return
        try:
            bot.send_chat_action(chat_id, "typing")
        except Exception:  # noqa: BLE001
            pass
        req = (req or "").strip()
        content = _ask_export_content(
            uid, chat_id, lang, req, user_name=m.from_user.first_name or ""
        )
        if not content:
            bot.reply_to(m, t(lang, "export.empty"))
            return
        raw = content

    if raw is None:
        bot.reply_to(m, t(lang, "export.usage"))
        return

    content = textx.clean_text(raw)
    if not content:
        bot.reply_to(m, t(lang, "export.empty"))
        return

    name = textx.filename_from_request(req or (m.text or ""), fallback="tai-lieu")
    try:
        _send_txt_file(
            bot=bot,
            chat_id=chat_id,
            filename=f"{name}.txt",
            content=content if content.endswith("\n") else content + "\n",
            caption=t(lang, "export.sent"),
            reply_to_id=m.message_id,
        )
    except Exception as e:  # noqa: BLE001
        log.exception("export file loi: %s", e)
        bot.reply_to(m, t(lang, "err.generic"))
        return

    try:
        repo.add_message(uid, "user", (m.text or req or "xuất file .txt")[:300])
        repo.add_message(uid, "assistant", f"[đã xuất file {name}.txt · {len(content)} ký tự]")
    except Exception:  # noqa: BLE001
        pass


# ------------------------------------------------------- HẸN GIỜ / NHẮC VIỆC

def _timer_flow(bot: TeleBot, m: Message, lang: str, req: dict) -> None:
    uid = m.from_user.id
    res = agent_api.set_timer(
        uid, m.chat.id, req["when"], req["text"], kind="remind", lang=lang
    )
    if res.get("ok"):
        bot.reply_to(
            m,
            t(lang, "timer.set", when=res.get("run_at_text") or req["when"], text=req["text"]),
        )
    else:
        bot.reply_to(m, t(lang, "timer.bad_time"))


def safe_edit(bot: TeleBot, call: CallbackQuery, text: str, markup=None) -> None:
    try:
        bot.edit_message_text(
            text, call.message.chat.id, call.message.message_id,
            reply_markup=markup, parse_mode="Markdown",
        )
    except Exception as e:  # noqa: BLE001
        msg = str(e).lower()
        if "not modified" in msg:
            return
        try:
            bot.edit_message_text(text, call.message.chat.id, call.message.message_id, reply_markup=markup)
        except Exception:  # noqa: BLE001
            bot.send_message(call.message.chat.id, text, reply_markup=markup)


def _pick_ocr_langs(caption: str, ui_lang: str, available: set[str]) -> str:
    """Chọn tổ hợp ngôn ngữ Tesseract tối ưu, không nhồi tất cả gây chậm & sai."""
    wanted = ["eng"]
    low = (caption or "").lower()

    if ui_lang == "vi" or any(k in low for k in ("tiếng việt", "vietnamese", "ảnh", "đọc")):
        wanted.append("vie")
    if ui_lang == "zh" or any(k in low for k in ("trung", "chinese", "中文", "汉语", "漢字")):
        wanted.append("chi_sim")
    if any(k in low for k in ("nhật", "japanese", "日本語")):
        wanted.append("jpn")
    if any(k in low for k in ("hàn", "korean", "한국어")):
        wanted.append("kor")

    chosen = [code for code in dict.fromkeys(wanted) if not available or code in available]
    if not chosen:
        chosen = ["eng"]
    return "+".join(chosen)


def _ocr_image_bytes(raw_bytes: bytes, caption: str = "", ui_lang: str = "vi") -> tuple[str, str]:
    """Đọc chữ từ bytes ảnh. Trả về (text, err_reason)."""
    if not raw_bytes:
        return "", "empty_bytes"
    try:
        import pytesseract
        from PIL import Image, ImageOps
    except Exception:  # noqa: BLE001
        return "", "missing_python_ocr"

    win_tess = r"C:\Program Files\Tesseract-OCR\tesseract.exe"
    if os.name == "nt" and Path(win_tess).exists():
        pytesseract.pytesseract.tesseract_cmd = win_tess

    try:
        available = set(pytesseract.get_languages(config=""))
    except Exception:  # noqa: BLE001
        available = set()

    tess_lang = _pick_ocr_langs(caption, ui_lang, available)

    try:
        img = Image.open(io.BytesIO(raw_bytes))
        img = ImageOps.exif_transpose(img).convert("L")
        max_side = 2000
        w, h = img.size
        if max(w, h) > max_side:
            scale = max_side / float(max(w, h))
            img = img.resize((max(1, int(w * scale)), max(1, int(h * scale))))
        text = (pytesseract.image_to_string(img, lang=tess_lang, config="--psm 6") or "").strip()
        return text, ""
    except Exception as e:  # noqa: BLE001
        return "", str(e)


def _extract_document_text(fname: str, raw_bytes: bytes) -> str:
    ext = Path(fname).suffix.lower()
    if ext == ".pdf":
        try:
            from app.pdf_ripper import rip_pdf_to_txt

            with tempfile.TemporaryDirectory() as td:
                out_txt = Path(td) / (Path(fname).stem + ".txt")
                rip_pdf_to_txt(raw_bytes, out_txt)
                txt = out_txt.read_text(encoding="utf-8", errors="replace").strip()
                if len(txt) > 12000:
                    txt = txt[:12000] + "\n...[đã cắt bớt vì quá dài]..."
                return txt or f"File PDF: {fname} (không trích được chữ)."
        except Exception as e:  # noqa: BLE001
            return f"File PDF: {fname} (lỗi rip PDF: {e})"
    if ext == ".zip":
        try:
            with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
                names = zf.namelist()
                parts = [
                    f"File ZIP: {fname} ({len(names)} mục)",
                    "Danh sách: " + ", ".join(names[:50]),
                ]
                for n in names:
                    if n.endswith("/"):
                        continue
                    n_ext = Path(n).suffix.lower()
                    if n_ext in _TEXT_EXTS or "readme" in n.lower():
                        data = zf.read(n)
                        if len(data) <= 20000:
                            txt = data.decode("utf-8", errors="replace").strip()
                            if txt:
                                parts.append(f"\n--- {n} ---\n{txt[:4000]}")
                return "\n".join(parts)
        except Exception as e:  # noqa: BLE001
            return f"File ZIP: {fname} (lỗi đọc zip: {e})"
    if ext in _TEXT_EXTS:
        txt = raw_bytes.decode("utf-8", errors="replace").strip()
        if len(txt) > 12000:
            txt = txt[:12000] + "\n...[đã cắt bớt vì quá dài]..."
        return txt
    return f"Tệp đính kèm: {fname} ({len(raw_bytes)} bytes, định dạng {ext or 'không rõ'})."


# ---------------------------------------------------------------- screens

def screen_main(lang: str, uid: int, group: bool = False, admin: bool = False) -> tuple[str, object]:
    st = repo.stats(uid)
    status = t(lang, "daily.ready") if st["can_daily"] else t(lang, "daily.done")
    text = (
        t(lang, "screen.main.title")
        + "\n\n"
        + t(lang, "screen.main.body", points=st["points"], daily_status=status)
    )
    return text, kbd.kb_main(lang, group, admin)


def screen_invite(lang: str, uid: int) -> tuple[str, object]:
    link = invite_link(uid)
    st = repo.stats(uid)
    text = t(lang, "screen.invite.title") + "\n\n" + t(
        lang,
        "screen.invite.body",
        invite_link=link,
        invited=st["invited"],
        valid=st["valid"],
        reward=f"{config.INVITE_REWARD_POINTS}",
    )
    return text, kbd.kb_invite(lang, link)


def screen_points(lang: str, uid: int) -> tuple[str, object]:
    st = repo.stats(uid)
    next_daily = "ngày mai" if not st["can_daily"] else "hôm nay"
    text = t(lang, "screen.points.title") + "\n\n" + t(
        lang, "screen.points.body",
        points=st["points"], used_today=st["used_today"], used_total=st["used_total"],
        valid=st["valid"], goal=st["goal"], percent=st["percent"], next_daily=next_daily,
    )
    return text, kbd.kb_points(lang)


def screen_topup(lang: str) -> tuple[str, object]:
    lines = [t(lang, "screen.topup.title"), "", t(lang, "screen.topup.body")]
    for p in config.TOPUP_PACKAGES:
        lines.append("  " + t(lang, "screen.topup.item", amount=p["amount"], points=p["points"]))
    return "\n".join(lines), kbd.kb_topup(lang, config.TOPUP_PACKAGES, config.ADMIN_USERNAME)


def screen_daily(lang: str, uid: int) -> tuple[str, object]:
    st = repo.stats(uid)
    if st["can_daily"]:
        text = t(lang, "screen.daily.title") + "\n\n" + t(
            lang, "screen.daily.body", daily_points=config.DAILY_GIFT_POINTS
        )
    else:
        text = t(lang, "screen.daily.title") + "\n\n" + t(
            lang, "screen.daily.done", next_daily="ngày mai"
        )
    return text, kbd.kb_daily(lang, st["can_daily"])


def screen_group(lang: str, chat_id: int, bot: TeleBot, title: str) -> tuple[str, object]:
    st = repo.group_stats(chat_id)
    try:
        members = bot.get_chat_member_count(chat_id)
    except Exception:  # noqa: BLE001
        members = 0
    text = t(lang, "screen.group.title", group_title=esc(title)) + "\n\n" + t(
        lang, "screen.group.body",
        members=members, msgs_today=st["msgs_today"],
        antispam=t(lang, "group.antispam.on") if st["antispam"] else t(lang, "group.antispam.off"),
        group_lang=lang_name(lang),
    )
    return text, kbd.kb_group(lang)


def screen_group_field(lang: str, field: str, chat_id: int) -> tuple[str, object]:
    if field == "welcome":
        cur = repo.group_get(chat_id, "welcome", t(lang, "group.welcome_default"))
        text = t(lang, "screen.group.welcome.title") + "\n\n" + t(lang, "screen.group.welcome.body", welcome=cur)
    elif field == "rules":
        cur = repo.group_get(chat_id, "rules", t(lang, "group.rules_default"))
        text = t(lang, "screen.group.rules.title") + "\n\n" + t(lang, "screen.group.rules.body", rules=cur)
    else:
        raw = repo.group_get(chat_id, "banwords", "")
        words = [w.strip() for w in str(raw).split(",") if w.strip()]
        listing = ", ".join(words[:30]) if words else "—"
        text = t(lang, "screen.group.banwords.title") + "\n\n" + t(
            lang, "screen.group.banwords.body", count=len(words), list=listing
        )
    return text, kbd.kb_cancel(lang, "m:group")


# ---------------------------------------------------------------- /start, /help

def register(bot: TeleBot) -> None:
    global ME
    try:
        ME = bot.get_me()
    except Exception as e:  # noqa: BLE001
        log.warning("get_me() loi, dung username du phong: %s", e)
        ME = None
    if ME is not None and not config.BOT_USERNAME:
        config.BOT_USERNAME = ME.username

    teach.register(bot)
    # Lệnh điều khiển MailHub (chủ bot, chat riêng). Phải đăng ký TRƯỚC
    # handler text cuối cùng, nếu không "/gmail ..." sẽ bị on_text nuốt mất.
    mailhub_cmds.register(bot, ctx_lang)

    def _process_file_batch(messages: list[Message], lang: str, grp: bool) -> None:
        if not messages:
            return
        head = messages[0]
        uid = head.from_user.id
        caption = next(((m.caption or "").strip() for m in messages if (m.caption or "").strip()), "")

        sections: list[str] = []
        ocr_failed = 0
        for idx, msg in enumerate(messages[:_MG_MAX_ITEMS], start=1):
            if msg.content_type == "photo" and msg.photo:
                photo = msg.photo[-1]
                try:
                    info = bot.get_file(photo.file_id)
                    tg_path = info.file_path or ""
                    raw_bytes = bot.download_file(tg_path) if tg_path else b""
                    repo.add_file(uid, f"photo_{photo.file_unique_id}.jpg", tg_path)
                except Exception as e:  # noqa: BLE001
                    sections.append(f"=== ẢNH {idx} (lỗi tải: {e}) ===")
                    ocr_failed += 1
                    continue

                ocr_text, err_reason = _ocr_image_bytes(raw_bytes, caption=caption, ui_lang=lang)
                if ocr_text:
                    sections.append(f"=== ẢNH {idx} (OCR {photo.width}x{photo.height}) ===\n{ocr_text[:6000]}")
                else:
                    ocr_failed += 1
                    sections.append(
                        f"=== ẢNH {idx} ({photo.width}x{photo.height}) ===\n"
                        f"(Không đọc được chữ từ ảnh — {err_reason or 'chưa bật OCR/vision'})"
                    )
            elif msg.document:
                doc = msg.document
                fname = doc.file_name or f"file_{idx}"
                try:
                    info = bot.get_file(doc.file_id)
                    tg_path = info.file_path or ""
                    raw_bytes = bot.download_file(tg_path) if tg_path else b""
                    repo.add_file(uid, fname, tg_path)
                except Exception as e:  # noqa: BLE001
                    sections.append(f"=== TỆP {idx}: {fname} (lỗi tải: {e}) ===")
                    continue
                extracted = _extract_document_text(fname, raw_bytes)
                if extracted:
                    sections.append(f"=== TỆP {idx}: {fname} ===\n{extracted}")
            else:
                sections.append(f"=== MỤC {idx} ({msg.content_type}) ===")

        if not sections:
            bot.reply_to(head, t(lang, "err.empty") + "\n\n" + t(lang, "menu.hint"))
            return

        joined = "\n\n".join(sections)
        if len(joined) > 16000:
            joined = joined[:16000] + "\n...[đã cắt bớt vì quá dài]..."

        if ocr_failed == len(messages) and not caption and all(m.content_type == "photo" for m in messages):
            bot.reply_to(
                head,
                "Bot nhận được ảnh nhưng chưa bật OCR/vision để đọc chữ trong ảnh. "
                "Bạn cài Tesseract OCR (có `vie`) hoặc gửi kèm câu hỏi / file .md/.txt nhé.",
            )
            return

        head.text = (
            f"{caption or 'Hãy phân tích và hướng dẫn dễ hiểu dựa trên các tệp/ảnh này.'}\n\n"
            f"{joined}"
        )
        _answer_with_ai(bot, head, lang, grp)

    def _flush_media_group(mg_key: str) -> None:
        with _mg_lock:
            entry = _mg_buffers.pop(mg_key, None)
        if not entry:
            return
        _process_file_batch(entry["messages"], entry["lang"], entry["grp"])

    # ------------------------------------------------------------ commands
    @bot.message_handler(commands=["start"])
    def cmd_start(m: Message) -> None:
        uid = m.from_user.id
        repo.ensure_user(uid, m.from_user.username or "", m.from_user.first_name or "")

        parts = (m.text or "").split(maxsplit=1)
        if len(parts) == 2 and parts[1].startswith("ref_"):
            try:
                inviter = int(parts[1][4:])
            except ValueError:
                inviter = 0
            if inviter and repo.add_invite(inviter, uid):
                try:
                    bot.send_message(
                        inviter,
                        t(u_lang(inviter), "screen.invite.title")
                        + "\n\n+1 người đã vào bằng link của bạn. "
                        f"Họ cần dùng thật {config.INVITE_VALID_MIN_MESSAGES} lượt thì điểm mới về.",
                    )
                except Exception:  # noqa: BLE001
                    pass

        lang = repo.get_user_lang(uid)
        if lang is None:
            lang = detect(m.from_user.language_code)
            repo.set_user_lang(uid, lang)

        if repo.is_fresh(uid):
            repo.mark_seen(uid)
            bot.send_message(
                m.chat.id,
                t(lang, "screen.start.body", name=esc(m.from_user.first_name or "bạn")),
                reply_markup=kbd.kb_lang(), parse_mode="Markdown",
            )
            return

        text, markup = screen_main(lang, uid)
        bot.send_message(m.chat.id, text, reply_markup=markup, parse_mode="Markdown")

    @bot.message_handler(commands=["menu"])
    def cmd_menu(m: Message) -> None:
        uid = m.from_user.id
        repo.ensure_user(uid, m.from_user.username or "", m.from_user.first_name or "")
        grp = m.chat.type in ("group", "supergroup")
        lang = ctx_lang(m.chat.id, uid, grp)
        if grp:
            repo.ensure_group(m.chat.id, m.chat.title or "")
        text, markup = screen_main(
            lang, uid, grp, grp and tg_admin(bot, m.chat.id, uid)
        )
        bot.send_message(m.chat.id, text, reply_markup=markup, parse_mode="Markdown")

    @bot.message_handler(commands=["help"])
    def cmd_help(m: Message) -> None:
        uid = m.from_user.id
        repo.ensure_user(uid)
        grp = m.chat.type in ("group", "supergroup")
        lang = ctx_lang(m.chat.id, uid, grp)
        bot.send_message(m.chat.id, t(lang, "help.body"), parse_mode="Markdown")

    @bot.message_handler(commands=["lang"])
    def cmd_lang(m: Message) -> None:
        uid = m.from_user.id
        repo.ensure_user(uid)
        grp = m.chat.type in ("group", "supergroup")
        lang = ctx_lang(m.chat.id, uid, grp)
        bot.send_message(
            m.chat.id,
            t(lang, "screen.lang.title") + "\n\n" + t(lang, "screen.lang.body", current=lang_name(lang)),
            reply_markup=kbd.kb_lang_current(lang, grp), parse_mode="Markdown",
        )

    @bot.message_handler(commands=["cancel", "stop"])
    def cmd_cancel(m: Message) -> None:
        uid = m.from_user.id
        repo.clear_state(uid)
        grp = m.chat.type in ("group", "supergroup")
        bot.send_message(m.chat.id, t(ctx_lang(m.chat.id, uid, grp), "toast.cancelled"))

    @bot.message_handler(commands=["export_txt", "txt"])
    def cmd_export_txt(m: Message) -> None:
        """Xuất .txt: reply 1 tin = xuất nguyên văn; kèm chữ = nhờ não VIẾT nội dung đó."""
        uid = m.from_user.id
        repo.ensure_user(uid, m.from_user.username or "", m.from_user.first_name or "")
        grp = m.chat.type in ("group", "supergroup")
        lang = ctx_lang(m.chat.id, uid, grp)

        parts = (m.text or "").split(maxsplit=1)
        payload = parts[1].strip() if len(parts) > 1 else ""

        raw = None
        replied = m.reply_to_message
        if replied is not None and (replied.text or replied.caption or "").strip():
            raw = (replied.text or replied.caption or "").strip()

        req = "" if raw else payload
        if not raw and not req:
            req = intent.export_request(m.text or "") or ""

        _export_flow(bot, m, lang, grp, req=req, raw=raw)

    @bot.message_handler(commands=["nhac", "remind"])
    def cmd_remind(m: Message) -> None:
        """Đặt nhắc việc: /nhac 20h30 họp với khách · /nhac sau 30 phút uống thuốc."""
        uid = m.from_user.id
        repo.ensure_user(uid, m.from_user.username or "", m.from_user.first_name or "")
        grp = m.chat.type in ("group", "supergroup")
        lang = ctx_lang(m.chat.id, uid, grp)
        req = intent.timer_request(m.text or "")
        if not req:
            bot.reply_to(m, t(lang, "timer.bad_time"))
            return
        if not _charge_turn(bot, m, lang):
            return
        _timer_flow(bot, m, lang, req)

    @bot.message_handler(commands=["hen", "nhac_list"])
    def cmd_timers(m: Message) -> None:
        uid = m.from_user.id
        repo.ensure_user(uid, m.from_user.username or "", m.from_user.first_name or "")
        grp = m.chat.type in ("group", "supergroup")
        lang = ctx_lang(m.chat.id, uid, grp)
        rows = agent_api.list_timers(uid)
        if not rows:
            bot.reply_to(m, t(lang, "timer.none"))
            return
        lines = [t(lang, "timer.list_head")]
        for r in rows[:15]:
            lines.append(f"#{r.get('id')} · {r.get('run_at_text') or r.get('run_at')} · {r.get('payload')}")
        bot.reply_to(m, "\n".join(lines))

    @bot.message_handler(commands=["huyhen", "cancel_timers"])
    def cmd_cancel_timers(m: Message) -> None:
        uid = m.from_user.id
        repo.ensure_user(uid, m.from_user.username or "", m.from_user.first_name or "")
        grp = m.chat.type in ("group", "supergroup")
        lang = ctx_lang(m.chat.id, uid, grp)
        parts = (m.text or "").split(maxsplit=1)
        which = parts[1].strip() if len(parts) > 1 else "all"
        res = agent_api.cancel_timers(uid, which)
        bot.reply_to(m, t(lang, "timer.cancelled", n=res.get("cancelled", 0)))

    @bot.message_handler(commands=["export_nap"])
    def cmd_export_nap(m: Message) -> None:
        uid = m.from_user.id
        repo.ensure_user(uid, m.from_user.username or "", m.from_user.first_name or "")
        grp = m.chat.type in ("group", "supergroup")
        lang = ctx_lang(m.chat.id, uid, grp)

        guide = (
            "# Huong dan luu va chay nap.py tren Windows (D:\\CRAZYTOP)\n"
            "# 1. Luu phan code Python ben duoi thanh D:\\CRAZYTOP\\nap.py\n"
            "# 2. Dung CRAZYTOP_TOKEN tu /opt/crazytop/.env (KHONG dung token bot Telegram)\n"
            "# 3. Chay tren CMD/PowerShell:\n"
            "#    Noi bo VPS: python nap.py 1.txt --api-url http://127.0.0.1:8100 --user-id 1\n"
            "#    Tu PC qua tunnel: python nap.py 1.txt --api-url http://127.0.0.1:18100 --token <CRAZYTOP_TOKEN> --user-id 1\n\n"
            + NAP_SCRIPT_PY
        )
        try:
            _send_txt_file(
                bot=bot,
                chat_id=m.chat.id,
                filename="nap_py_script.txt",
                content=guide,
                caption="📄 Script nap.py (nhớ dùng CRAZYTOP_TOKEN, không dùng token bot)",
                reply_to_id=m.message_id,
            )
        except Exception as e:  # noqa: BLE001
            log.exception("export_nap loi: %s", e)
            bot.reply_to(m, t(lang, "err.generic"))

    @bot.message_handler(commands=["draw", "image"])
    def cmd_draw(m: Message) -> None:
        uid = m.from_user.id
        repo.ensure_user(uid, m.from_user.username or "", m.from_user.first_name or "")
        grp = m.chat.type in ("group", "supergroup")
        lang = ctx_lang(m.chat.id, uid, grp)

        parts = (m.text or "").split(maxsplit=1)
        prompt = parts[1].strip() if len(parts) > 1 else ""
        if not prompt:
            bot.reply_to(
                m,
                "Dùng: `/draw <mô tả ảnh>`\nVí dụ: `/draw một chú mèo lập trình viên cyberpunk`",
                parse_mode="Markdown",
            )
            return

        if not rate_ok(uid):
            bot.reply_to(m, t(lang, "toast.too_fast"))
            return

        if not repo.spend(uid, config.COST_PER_MESSAGE):
            bot.reply_to(m, t(lang, "toast.not_enough_points"))
            try:
                tup, mk = screen_topup(lang)
                bot.send_message(m.chat.id, tup, reply_markup=mk, parse_mode="Markdown")
            except Exception:  # noqa: BLE001
                pass
            return

        wait_msg = bot.reply_to(m, "🎨 Đang tạo ảnh, chờ chút...")
        try:
            encoded = urllib.parse.quote(prompt)
            url = f"https://image.pollinations.ai/prompt/{encoded}?width=1024&height=1024&nologo=true"
            req = urllib.request.Request(url, headers={"User-Agent": "CRAZYTOP-Bot/1.0"})
            with urllib.request.urlopen(req, timeout=45) as resp:
                img_bytes = resp.read()
            bot.send_photo(m.chat.id, img_bytes, caption=f"✨ {prompt}", reply_to_message_id=m.message_id)
            try:
                bot.delete_message(m.chat.id, wait_msg.message_id)
            except Exception:  # noqa: BLE001
                pass
        except Exception as e:  # noqa: BLE001
            bot.edit_message_text(f"Không tạo được ảnh: {e}", m.chat.id, wait_msg.message_id)

    # ------------------------------------------------------------ callbacks
    @bot.callback_query_handler(func=lambda c: True)
    def on_callback(call: CallbackQuery) -> None:
        data = call.data or ""
        uid = call.from_user.id
        chat_id = call.message.chat.id if call.message else 0
        grp = bool(call.message and call.message.chat.type in ("group", "supergroup"))
        repo.ensure_user(uid, call.from_user.username or "", call.from_user.first_name or "")
        if grp:
            repo.ensure_group(chat_id, call.message.chat.title or "")
        lang = ctx_lang(chat_id, uid, grp)

        if data == "noop":
            bot.answer_callback_query(call.id)
            return

        if data.startswith("lang:set:"):
            new_lang = data.split(":")[2]
            if new_lang not in ("vi", "en", "zh"):
                bot.answer_callback_query(call.id)
                return
            if grp:
                if not tg_admin(bot, chat_id, uid):
                    bot.answer_callback_query(call.id, t(lang, "toast.only_admin"), show_alert=True)
                    return
                repo.set_group_lang(chat_id, new_lang)
            else:
                repo.set_user_lang(uid, new_lang)
            bot.answer_callback_query(call.id, t(new_lang, "toast.lang_changed"))
            text, markup = screen_main(
                new_lang, uid, grp, grp and tg_admin(bot, chat_id, uid)
            )
            safe_edit(bot, call, text, markup)
            return

        if data == "m:main":
            text, markup = screen_main(lang, uid, grp, grp and tg_admin(bot, chat_id, uid))
            safe_edit(bot, call, text, markup)
            return

        if data == "m:invite":
            text, markup = screen_invite(lang, uid)
            safe_edit(bot, call, text, markup)
            return

        if data == "m:points":
            text, markup = screen_points(lang, uid)
            safe_edit(bot, call, text, markup)
            return

        if data == "m:topup":
            text, markup = screen_topup(lang)
            safe_edit(bot, call, text, markup)
            return

        if data == "m:daily":
            text, markup = screen_daily(lang, uid)
            safe_edit(bot, call, text, markup)
            return

        if data == "m:newchat":
            text = t(lang, "screen.newchat.title") + "\n\n" + t(lang, "screen.newchat.body")
            safe_edit(bot, call, text, kbd.kb_newchat(lang))
            return

        if data == "m:tools":
            text = t(lang, "screen.tools.title") + "\n\n" + t(lang, "screen.tools.body")
            safe_edit(bot, call, text, kbd.kb_tools(lang))
            return

        if data == "m:feedback":
            text = t(lang, "screen.feedback.title") + "\n\n" + t(lang, "screen.feedback.body")
            safe_edit(bot, call, text, kbd.kb_feedback(lang))
            return

        if data == "m:lang":
            extra = "\n\n" + t(lang, "screen.lang.group_note") if grp else ""
            text = t(lang, "screen.lang.title") + "\n\n" + t(lang, "screen.lang.body", current=lang_name(lang)) + extra
            safe_edit(bot, call, text, kbd.kb_lang_current(lang, grp))
            return

        if data == "m:wipe":
            text = t(lang, "screen.wipe.title") + "\n\n" + t(lang, "screen.wipe.body")
            safe_edit(bot, call, text, kbd.kb_wipe(lang, 1))
            return

        if data == "m:group":
            if not grp or not tg_admin(bot, chat_id, uid):
                bot.answer_callback_query(call.id, t(lang, "toast.only_admin"), show_alert=True)
                return
            text, markup = screen_group(lang, chat_id, bot, call.message.chat.title or "")
            safe_edit(bot, call, text, markup)
            return

        if data == "act:copy:invite":
            link = invite_link(uid)
            bot.answer_callback_query(call.id, link, show_alert=True)
            return

        if data == "act:daily:claim":
            ok, n = repo.claim_daily(uid)
            if not ok:
                bot.answer_callback_query(call.id, t(lang, "toast.daily_used"), show_alert=True)
            else:
                bot.answer_callback_query(call.id, t(lang, "toast.daily_ok", n=n), show_alert=True)
            text, markup = screen_daily(lang, uid)
            safe_edit(bot, call, text, markup)
            return

        if data == "act:newchat:yes":
            repo.clear_chat(uid)
            repo.clear_state(uid)
            bot.answer_callback_query(call.id, t(lang, "toast.newchat_done"))
            text, markup = screen_main(lang, uid, grp, grp and tg_admin(bot, chat_id, uid))
            safe_edit(bot, call, text, markup)
            return

        if data == "act:wipe:confirm":
            text = t(lang, "screen.wipe.confirm")
            safe_edit(bot, call, text, kbd.kb_wipe(lang, 2))
            return

        if data == "act:wipe:confirm2":
            result = repo.wipe_user(uid)
            bot.answer_callback_query(call.id, t(lang, "toast.wipe_done"), show_alert=True)
            text, markup = screen_main(lang, uid, grp, grp and tg_admin(bot, chat_id, uid))
            safe_edit(bot, call, text, markup)
            log.info("wipe uid=%s %s", uid, result)
            return

        if data.startswith("act:topup:"):
            pkg_id = data.split(":")[2]
            pkg = next((p for p in config.TOPUP_PACKAGES if p["id"] == pkg_id), None)
            if not pkg:
                bot.answer_callback_query(call.id)
                return
            tid = repo.create_topup(uid, pkg["id"], pkg["amount"], pkg["points"])
            if config.ADMIN_CHAT_ID:
                try:
                    bot.send_message(
                        config.ADMIN_CHAT_ID,
                        f"💎 Yêu cầu nạp #{tid}\nUser: {uid} (@{call.from_user.username or '—'})\n"
                        f"Gói: {pkg['amount']} → {pkg['points']} điểm",
                    )
                except Exception:  # noqa: BLE001
                    pass
            bot.answer_callback_query(
                call.id, f"#{tid} — đã ghi nhận, chờ admin xác nhận.", show_alert=True
            )
            return

        if data == "act:feedback:start":
            repo.set_state(uid, "await_feedback")
            bot.answer_callback_query(call.id)
            bot.send_message(chat_id, t(lang, "state.prompt.feedback"), reply_markup=kbd.kb_cancel(lang))
            return

        if data.startswith("act:tool:"):
            name = data.split(":")[2]
            skill = t(lang, f"tool.{name}.skill")
            repo.set_state(uid, f"await_tool:{name}", {"skill": skill})
            bot.answer_callback_query(call.id)
            bot.send_message(chat_id, t(lang, "tool.prompt"), reply_markup=kbd.kb_cancel(lang))
            return

        if data == "act:antispam:toggle":
            if not grp or not tg_admin(bot, chat_id, uid):
                bot.answer_callback_query(call.id, t(lang, "toast.only_admin"), show_alert=True)
                return
            cur = bool(repo.group_get(chat_id, "antispam", 1))
            repo.group_set(chat_id, "antispam", 0 if cur else 1)
            bot.answer_callback_query(call.id, t(lang, "group.antispam.saved"))
            st = repo.group_stats(chat_id)
            text = t(lang, "screen.group.antispam.title") + "\n\n" + t(
                lang, "screen.group.antispam.body",
                status=t(lang, "group.antispam.on") if st["antispam"] else t(lang, "group.antispam.off"),
                limit=config.GROUP_SPAM_LIMIT, seconds=config.GROUP_SPAM_WINDOW,
            )
            safe_edit(bot, call, text, kbd.kb_antispam(lang, st["antispam"]))
            return

        if data.startswith("g:"):
            if not grp or not tg_admin(bot, chat_id, uid):
                bot.answer_callback_query(call.id, t(lang, "toast.only_admin"), show_alert=True)
                return
            what = data.split(":", 1)[1]
            if what in ("welcome", "rules", "banwords"):
                repo.set_state(uid, f"await_group:{what}", {"chat_id": chat_id})
                text, markup = screen_group_field(lang, what, chat_id)
                safe_edit(bot, call, text, markup)
                bot.answer_callback_query(call.id, t(lang, "state.prompt.group"))
                return
            if what == "antispam":
                st = repo.group_stats(chat_id)
                text = t(lang, "screen.group.antispam.title") + "\n\n" + t(
                    lang, "screen.group.antispam.body",
                    status=t(lang, "group.antispam.on") if st["antispam"] else t(lang, "group.antispam.off"),
                    limit=config.GROUP_SPAM_LIMIT, seconds=config.GROUP_SPAM_WINDOW,
                )
                safe_edit(bot, call, text, kbd.kb_antispam(lang, st["antispam"]))
                return
            if what == "stats":
                st = repo.group_stats(chat_id)
                try:
                    members = bot.get_chat_member_count(chat_id)
                except Exception:  # noqa: BLE001
                    members = 0
                text = t(lang, "screen.group.stats.title") + "\n\n" + t(
                    lang, "screen.group.stats.body",
                    members=members, msgs_today=st["msgs_today"], msgs_total=st["msgs_total"],
                    banned=st["banned"], spam=st["spam"],
                )
                safe_edit(bot, call, text, kbd.kb_group_settings(lang))
                return
            if what == "lang":
                text = t(lang, "screen.group.lang.title") + "\n\n" + t(
                    lang, "screen.lang.body", current=lang_name(lang)
                ) + "\n\n" + t(lang, "screen.lang.group_note")
                safe_edit(bot, call, text, kbd.kb_lang_current(lang, True))
                return
            if what == "settings":
                text = t(lang, "screen.group.settings.title") + "\n\n" + t(lang, "screen.group.settings.body")
                safe_edit(bot, call, text, kbd.kb_group_settings(lang))
                return
            bot.answer_callback_query(call.id)
            return

        bot.answer_callback_query(call.id)

    # ------------------------------------------------------------ group events
    @bot.message_handler(content_types=["new_chat_members"])
    def on_new_members(m: Message) -> None:
        repo.ensure_group(m.chat.id, m.chat.title or "")
        lang = repo.get_group_lang(m.chat.id)
        for user in m.new_chat_members:
            if user.is_bot:
                continue
            tpl = repo.group_get(m.chat.id, "welcome", t(lang, "group.welcome_default"))
            try:
                text = str(tpl).format(name=esc(user.first_name or "bạn"), group=esc(m.chat.title or ""))
            except (KeyError, IndexError, ValueError):
                text = tpl
            bot.send_message(m.chat.id, text, parse_mode="Markdown")

    @bot.message_handler(content_types=["left_chat_member"])
    def on_left(m: Message) -> None:
        pass

    @bot.message_handler(content_types=["document", "photo", "audio", "video", "voice"])
    def on_file(m: Message) -> None:
        uid = m.from_user.id
        repo.ensure_user(uid, m.from_user.username or "", m.from_user.first_name or "")
        grp = m.chat.type in ("group", "supergroup")
        if grp:
            repo.ensure_group(m.chat.id, m.chat.title or "")
            if not _mentioned(m):
                return
        lang = ctx_lang(m.chat.id, uid, grp)

        mg_id = getattr(m, "media_group_id", None)
        if mg_id:
            mg_key = f"{m.chat.id}:{uid}:{mg_id}"
            with _mg_lock:
                entry = _mg_buffers.get(mg_key)
                if entry is None:
                    entry = {"messages": [], "lang": lang, "grp": grp, "timer": None}
                    _mg_buffers[mg_key] = entry
                if len(entry["messages"]) < _MG_MAX_ITEMS:
                    entry["messages"].append(m)
                old_timer = entry.get("timer")
                if old_timer is not None:
                    old_timer.cancel()
                timer = threading.Timer(_MG_WAIT_SECONDS, _flush_media_group, args=(mg_key,))
                timer.daemon = True
                entry["timer"] = timer
                timer.start()
            return

        _process_file_batch([m], lang, grp)

    # ------------------------------------------------------------ text
    @bot.message_handler(content_types=["text"])
    def on_text(m: Message) -> None:
        uid = m.from_user.id
        repo.ensure_user(uid, m.from_user.username or "", m.from_user.first_name or "")
        grp = m.chat.type in ("group", "supergroup")
        if grp:
            repo.ensure_group(m.chat.id, m.chat.title or "")
            if _moderate(bot, m):
                return
        lang = ctx_lang(m.chat.id, uid, grp)

        state, sdata = repo.get_state(uid)
        if state:
            if state == "await_feedback":
                repo.clear_state(uid)
                text = (m.text or "").strip()
                if len(text) > 2000:
                    bot.reply_to(m, t(lang, "screen.feedback.toolong"))
                    return
                tid = repo.create_ticket(uid, text)
                if config.ADMIN_CHAT_ID:
                    try:
                        bot.send_message(
                            config.ADMIN_CHAT_ID,
                            f"🐞 Ticket #{tid} từ {uid} (@{m.from_user.username or '—'})\n\n{text}",
                        )
                    except Exception:  # noqa: BLE001
                        pass
                bot.reply_to(m, t(lang, "screen.feedback.sent", ticket_id=tid))
                return

            if state.startswith("await_tool:"):
                repo.clear_state(uid)
                return _answer_with_ai(bot, m, lang, grp, skill=sdata.get("skill"))

            if state.startswith("teach:"):
                raw_text = (m.text or "").strip()
                if raw_text.startswith("/"):
                    repo.clear_state(uid)
                    bot.reply_to(m, t(lang, "toast.cancelled"))
                    return
                try:
                    handled = bool(teach.handle_state(bot, m, lang, state, sdata))
                except Exception as e:  # noqa: BLE001
                    log.exception("teach.handle_state loi: %s", e)
                    repo.clear_state(uid)
                    bot.reply_to(m, f"Lỗi luồng /teach, đã huỷ trạng thái: {e}")
                    return
                if handled:
                    return
                return

            if state.startswith("await_group:"):
                field = state.split(":", 1)[1]
                repo.clear_state(uid)
                chat_id = int(sdata.get("chat_id") or m.chat.id)
                if not tg_admin(bot, chat_id, uid):
                    bot.reply_to(m, t(lang, "toast.only_admin"))
                    return
                val = (m.text or "").strip()
                if field == "banwords":
                    repo.group_set(chat_id, "banwords", "" if val == "-" else val)
                    msg = t(lang, "group.banwords.deleted") if val == "-" else t(lang, "group.saved")
                else:
                    repo.group_set(chat_id, field, val)
                    msg = t(lang, "group.saved")
                bot.reply_to(m, msg)
                return

        if grp and not _mentioned(m):
            return

        # 1) "viết bài X rồi xuất file .txt" → viết nội dung rồi GỬI FILE,
        #    không trả lời suông và không xuất lại lời người dùng (lỗi bản 3.2).
        exp_req = intent.export_request(m.text or "")
        if exp_req is not None:
            if _charge_turn(bot, m, lang):
                _export_flow(bot, m, lang, grp, req=exp_req, charged=True)
            return

        # 2) "nhắc mình 20h30 họp" → đặt hẹn giờ luôn, khỏi để model 3b đoán giờ.
        treq = intent.timer_request(m.text or "")
        if treq is not None:
            if _charge_turn(bot, m, lang):
                _timer_flow(bot, m, lang, treq)
            return

        _answer_with_ai(bot, m, lang, grp)

    log.info("handlers registered")


# ---------------------------------------------------------------- internals

def _mentioned(m: Message) -> bool:
    text = (m.text or "")
    if ME and f"@{ME.username}".lower() in text.lower():
        return True
    r = m.reply_to_message
    if r and r.from_user and ME and r.from_user.id == ME.id:
        return True
    return False


def _moderate(bot: TeleBot, m: Message) -> bool:
    """Trả True nếu đã xử lý (xoá tin) — không chạy tiếp AI."""
    chat_id, uid = m.chat.id, m.from_user.id
    text = (m.text or "").lower()
    repo.group_bump(chat_id, "msgs_today")
    repo.group_bump(chat_id, "msgs_total")
    lang = repo.get_group_lang(chat_id)

    raw = repo.group_get(chat_id, "banwords", "")
    words = [w.strip().lower() for w in str(raw).split(",") if w.strip()]
    for w in words:
        if w and w in text:
            try:
                bot.delete_message(chat_id, m.message_id)
                bot.send_message(chat_id, t(lang, "group.warn.banword", name=esc(m.from_user.first_name or "")))
            except Exception:  # noqa: BLE001
                pass
            repo.group_bump(chat_id, "banned_cnt")
            return True

    if repo.group_get(chat_id, "antispam", 1):
        key = (chat_id, uid)
        dq = _spam[key]
        now = time.time()
        dq.append(now)
        while dq and now - dq[0] > config.GROUP_SPAM_WINDOW:
            dq.popleft()
        if len(dq) > config.GROUP_SPAM_LIMIT:
            dq.clear()
            try:
                bot.delete_message(chat_id, m.message_id)
                bot.send_message(chat_id, t(lang, "group.warn.spam", name=esc(m.from_user.first_name or "")))
            except Exception:  # noqa: BLE001
                pass
            repo.group_bump(chat_id, "spam_cnt")
            return True
    return False


def _answer_with_ai(bot: TeleBot, m: Message, lang: str, grp: bool, skill: str | None = None) -> None:
    uid = m.from_user.id
    text = (m.text or "").strip()
    if not text:
        return

    if not rate_ok(uid):
        bot.reply_to(m, t(lang, "toast.too_fast"))
        return

    if not repo.spend(uid, config.COST_PER_MESSAGE):
        bot.reply_to(m, t(lang, "toast.not_enough_points"))
        try:
            tup, mk = screen_topup(lang)
            bot.send_message(m.chat.id, tup, reply_markup=mk, parse_mode="Markdown")
        except Exception:  # noqa: BLE001
            pass
        return

    repo.bump_msg_count(uid)
    inviter, just_valid = repo.try_validate_invite(uid, config.INVITE_VALID_MIN_MESSAGES)
    if just_valid and inviter:
        repo.add_points(inviter, config.INVITE_REWARD_POINTS)
        repo.add_points(uid, config.INVITE_REWARD_POINTS)
        try:
            bot.send_message(
                inviter,
                f"🎉 Một người bạn mời đã dùng thật.\n"
                f"+{config.INVITE_REWARD_POINTS} điểm cho bạn, +{config.INVITE_REWARD_POINTS} cho họ.",
            )
        except Exception:  # noqa: BLE001
            pass
        if not grp:
            try:
                bot.send_message(m.chat.id, f"+{config.INVITE_REWARD_POINTS} điểm từ link mời 🎉")
            except Exception:  # noqa: BLE001
                pass

    try:
        bot.send_chat_action(m.chat.id, "typing")
    except Exception:  # noqa: BLE001
        pass

    hist = repo.history(uid, limit=12) if not grp else []
    answer = _stream_answer(bot, m, lang, text, hist, skill)

    if answer is None:
        return

    repo.add_message(uid, "user", text)
    repo.add_message(uid, "assistant", answer)


def _stream_answer(bot: TeleBot, m: Message, lang: str, text: str, hist, skill: str | None) -> str | None:
    """Trả lời kiểu 'chảy': hiện chữ ngay khi model còn đang viết."""
    painter = live.LiveAnswer(bot, m, lang) if config.STREAM_ENABLED else None
    if painter is not None:
        painter.start_priming()
    streamed = False
    failed = False
    final = ""

    if painter is not None:
        flow = ai.chat_stream(
            user_id=m.from_user.id,
            text=text,
            lang=lang,
            user_name=m.from_user.first_name or "",
            skill=skill,
            history=hist,
            chat_id=m.chat.id,
        )
        try:
            for ev in flow:
                kind = ev.get("type")
                if kind == "delta":
                    streamed = True
                    painter.push(ev.get("text") or "")
                elif kind == "reset":
                    painter.reset()
                elif kind == "done":
                    final = (ev.get("answer") or "").strip()
                    streamed = True
                    break
                elif kind == "error":
                    log.warning("stream dừng: %s", ev.get("error"))
                    failed = True
                    break
        finally:
            close = getattr(flow, "close", None)
            if close:
                try:
                    close()
                except Exception:  # noqa: BLE001
                    pass

    if painter is None or not (streamed or painter.started):
        res = ai.chat(
            user_id=m.from_user.id,
            text=text,
            lang=lang,
            user_name=m.from_user.first_name or "",
            skill=skill,
            history=hist,
            chat_id=m.chat.id,
        )
        if not res.get("ok"):
            _say_error(bot, m, lang, painter, "err.ai_offline")
            return None
        answer = (res.get("answer") or "").strip()
        if not answer:
            _say_error(bot, m, lang, painter, "err.generic")
            return None
        send_long(bot, m.chat.id, answer, lang=lang)
        return answer

    answer = (painter.finish() or final).strip()

    if answer and not painter.text:
        rest = painter.show(answer)
        if rest:
            send_long(bot, m.chat.id, rest, lang=lang)
        return answer

    if not answer:
        _say_error(bot, m, lang, painter, "err.ai_offline" if failed else "err.generic")
        return None

    return answer


def _say_error(bot: TeleBot, m: Message, lang: str, painter, key: str) -> None:
    """Báo lỗi mà không để lại tin 'đang nghĩ' treo và không gửi trùng 2 tin."""
    msg = t(lang, key)
    if painter is not None and painter.started:
        painter.show(msg)
    else:
        send_long(bot, m.chat.id, msg, lang=lang)