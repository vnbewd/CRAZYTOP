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
"""
from __future__ import annotations

import logging
import os
import re
import time
from collections import defaultdict, deque
from pathlib import Path

from telebot import TeleBot
from telebot.types import CallbackQuery, Message

from . import ai, config, keyboards as kbd, repo
from .i18n import detect, lang_name, t

log = logging.getLogger(__name__)

ME = None                 # set trong register()


def me_username() -> str:
    """Username bot de dung link moi. KHONG duoc crash neu get_me() loi.

    Bay that: get_me() timeout / token chua cau hinh -> ME = None
    -> screen_invite nem AttributeError -> man "Moi ban be" chet, mat luon
    vong tang truong (man quan trong nhat cua bot). Luon co lop du phong.
    """
    if ME is not None and getattr(ME, "username", None):
        return ME.username
    return config.BOT_USERNAME or "CrazyTopBot"


def invite_link(uid: int) -> str:
    return "https://t.me/" + me_username() + "?start=ref_" + str(uid)
_last_call: dict[int, float] = {}
_admin_cache: dict[tuple[int, int], tuple[float, bool]] = {}
_spam: dict[tuple[int, int], deque] = defaultdict(deque)
# file người dùng vừa gửi: uid -> (thời điểm, {path, name, kind}) để hỏi tiếp không cần gửi lại
_last_upload: dict[int, tuple[float, dict]] = {}
IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".heic", ".heif", ".tiff"}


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


def is_bot_admin(uid: int) -> bool:
    return bool(config.ADMIN_CHAT_ID) and uid == config.ADMIN_CHAT_ID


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
        # Markdown vỡ hoặc tin không sửa được → gửi tin mới
        try:
            bot.edit_message_text(text, call.message.chat.id, call.message.message_id, reply_markup=markup)
        except Exception:  # noqa: BLE001
            bot.send_message(call.message.chat.id, text, reply_markup=markup)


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
    except Exception as e:  # noqa: BLE001 — mat mang luc khoi dong KHONG duoc lam chet bot
        log.warning("get_me() loi, dung username du phong: %s", e)
        ME = None
    if ME is not None and not config.BOT_USERNAME:
        config.BOT_USERNAME = ME.username

    # ------------------------------------------------------------ commands
    @bot.message_handler(commands=["start"])
    def cmd_start(m: Message) -> None:
        uid = m.from_user.id
        repo.ensure_user(uid, m.from_user.username or "", m.from_user.first_name or "")

        # deep link: /start ref_<inviter_id>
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
        if lang is None:                       # lần đầu: đoán theo Telegram, KHÔNG bắt chọn lại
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

    @bot.message_handler(commands=["cancel"])
    def cmd_cancel(m: Message) -> None:
        uid = m.from_user.id
        repo.clear_state(uid)
        grp = m.chat.type in ("group", "supergroup")
        bot.send_message(m.chat.id, t(ctx_lang(m.chat.id, uid, grp), "toast.cancelled"))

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

        # ----- đổi ngôn ngữ: 4 bước đúng thứ tự, dựng lại CẢ chữ VÀ nút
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

        # ----- điều hướng màn hình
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

        # ----- hành động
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

        # ----- nhóm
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
        lang = ctx_lang(m.chat.id, uid, grp)
        if grp and not _mentioned(m):
            return
        doc = m.document
        if doc:
            try:
                info = bot.get_file(doc.file_id)
                repo.add_file(uid, doc.file_name or "file", info.file_path or "")
            except Exception:  # noqa: BLE001
                pass
        _handle_upload(bot, m, lang, grp)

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

        # ----- đang chờ nhập?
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

        # ----- trong nhóm: chỉ trả lời khi được gọi
        if grp and not _mentioned(m):
            return

        _answer_with_ai(bot, m, lang, grp)

    log.info("handlers registered")


# ---------------------------------------------------------------- internals

def _mentioned(m: Message) -> bool:
    text = (m.text or m.caption or "")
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


def _safe_name(name: str) -> str:
    """Tên file do người dùng đặt → bỏ mọi ký tự lạ, không cho thoát thư mục."""
    base = os.path.basename(str(name or "file"))
    base = re.sub(r"[^\w.\- ]+", "_", base, flags=re.UNICODE).strip(" ._")
    return (base or "file")[:80]


def _download(bot: TeleBot, file_id: str, dest: Path) -> bool:
    """Tải file Telegram về máy. Trả False nếu rỗng/lỗi."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    info = bot.get_file(file_id)
    raw = bot.download_file(info.file_path)
    if not raw:
        return False
    dest.write_bytes(raw)
    return dest.exists() and dest.stat().st_size > 0


def _remember_upload(uid: int, path: str, name: str, kind: str) -> None:
    _last_upload[uid] = (time.time(), {"path": path, "name": name, "kind": kind})


def _upload_hint(uid: int) -> str:
    """Nhắc model rằng file vừa gửi vẫn còn → hỏi tiếp được mà không phải gửi lại."""
    hit = _last_upload.get(uid)
    if not hit:
        return ""
    ts, info = hit
    if time.time() - ts > config.UPLOAD_TTL_SECONDS:
        _last_upload.pop(uid, None)
        return ""
    tool = "see_image" if info.get("kind") == "image" else "read_document"
    return (
        f"[Ngữ cảnh: người dùng vừa gửi '{info.get('name')}' (đường dẫn {info.get('path')}). "
        f"Nếu cần xem lại nội dung, gọi tool {tool} với path='{info.get('path')}'.]"
    )


def _handle_upload(bot: TeleBot, m: Message, lang: str, grp: bool) -> None:
    """Ảnh → model thị giác; file (nén/tài liệu/text) → đọc nội dung rồi trả lời.

    Điểm trừ giống 1 lượt chat; nếu không đọc được thì hoàn lại điểm.
    """
    uid = m.from_user.id
    photo = m.photo[-1] if getattr(m, "photo", None) else None
    doc = getattr(m, "document", None)
    if not photo and not doc:
        bot.reply_to(m, t(lang, "err.file_unsupported"))
        return

    name = (doc.file_name if doc else "") or "photo.jpg"
    if doc and (doc.file_size or 0) > config.FILE_MAX_MB * 1024 * 1024:
        bot.reply_to(m, t(lang, "err.file_too_big", max=config.FILE_MAX_MB))
        return

    if not _charge(bot, m, lang, grp):
        return

    try:
        bot.send_chat_action(m.chat.id, "typing")
    except Exception:  # noqa: BLE001
        pass

    dest = config.UPLOAD_DIR / str(uid) / f"{int(time.time())}_{m.message_id}_{_safe_name(name)}"
    try:
        ok = _download(bot, photo.file_id if photo else doc.file_id, dest)
    except Exception as e:  # noqa: BLE001 — mạng Telegram chập chờn
        log.warning("Tải file lỗi: %s", e)
        ok = False
    if not ok:
        repo.add_points(uid, config.COST_PER_MESSAGE)      # không đọc được → trả điểm
        bot.reply_to(m, t(lang, "err.file_read"))
        return

    try:
        rel = dest.relative_to(config.WORKDIR).as_posix()
    except ValueError:
        rel = str(dest)

    caption = (m.caption or "").strip()
    kind = "image" if photo or dest.suffix.lower() in IMAGE_EXT else "file"
    try:
        if kind == "image":
            res = ai.vision(rel, caption, lang, uid, m.from_user.first_name or "")
        else:
            res = ai.read_file(rel, caption, lang, uid, m.from_user.first_name or "")
    except Exception as e:  # noqa: BLE001
        log.error("Xử lý file lỗi: %s", e)
        res = {"ok": False, "error": "read_failed"}

    if not res.get("ok"):
        repo.add_points(uid, config.COST_PER_MESSAGE)
        err = res.get("error") or ""
        if err in ("model_unavailable", "ai_error"):
            key = "err.ai_offline"
        elif err == "vision_unavailable":
            key = "err.vision_off"
        elif err in ("unsupported", "file_not_found"):
            key = "err.file_unsupported"
        else:
            key = "err.file_read"
        bot.reply_to(m, t(lang, key))
        return

    answer = res.get("answer") or t(lang, "err.generic")
    repo.add_message(uid, "user", f"[{'ảnh' if kind == 'image' else 'file'}: {name}] {caption}".strip())
    repo.add_message(uid, "assistant", answer)
    _remember_upload(uid, rel, name, kind)
    send_long(bot, m.chat.id, answer, lang=lang)


def _charge(bot: TeleBot, m: Message, lang: str, grp: bool) -> bool:
    """Chống spam + trừ điểm + thưởng mời. Trả False nếu không được chạy tiếp."""
    uid = m.from_user.id

    if not rate_ok(uid):
        bot.reply_to(m, t(lang, "toast.too_fast"))
        return False

    if not repo.spend(uid, config.COST_PER_MESSAGE):
        bot.reply_to(m, t(lang, "toast.not_enough_points"))
        try:
            tup, mk = screen_topup(lang)
            bot.send_message(m.chat.id, tup, reply_markup=mk, parse_mode="Markdown")
        except Exception:  # noqa: BLE001
            pass
        return False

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
    return True


LINK_RE = re.compile(r"github\.com/[\w.\-]+/[\w.\-]+|(?:drive|docs)\.google\.com/", re.I)


def _answer_with_ai(bot: TeleBot, m: Message, lang: str, grp: bool, skill: str | None = None) -> None:
    uid = m.from_user.id
    text = (m.text or "").strip()
    if not text:
        return

    if not _charge(bot, m, lang, grp):
        return

    try:
        bot.send_chat_action(m.chat.id, "typing")
    except Exception:  # noqa: BLE001
        pass

    # dán link GitHub / Google Drive → đọc thật nội dung rồi trả lời (không để model tự bịa)
    if LINK_RE.search(text):
        lr = ai.link(text=text, lang=lang, user_id=uid, user_name=m.from_user.first_name or "")
        if lr.get("ok") and lr.get("answer"):
            repo.add_message(uid, "user", text)
            repo.add_message(uid, "assistant", lr["answer"])
            send_long(bot, m.chat.id, lr["answer"], lang=lang)
            return
        if lr.get("error") == "model_unavailable":
            repo.add_points(uid, config.COST_PER_MESSAGE)      # không trả lời được → hoàn điểm
            bot.reply_to(m, t(lang, "err.ai_offline"))
            return
        if lr.get("error") not in (None, "no_link"):
            bot.reply_to(m, t(lang, "err.link_read"))
            return
        # no_link → rơi xuống chat thường

    # câu hỏi tiếp về file vừa gửi: nhắc model biết file còn đó + tool để đọc lại
    prompt = text
    hint = _upload_hint(uid)
    if hint:
        prompt = f"{hint}\n\n{text}"

    hist = repo.history(uid, limit=12) if not grp else []
    res = ai.chat(
        user_id=uid,
        text=prompt,
        lang=lang,
        user_name=m.from_user.first_name or "",
        skill=skill,
        history=hist,
    )

    if not res.get("ok"):
        bot.reply_to(m, t(lang, "err.ai_offline"))
        return

    answer = res.get("answer") or t(lang, "err.generic")
    repo.add_message(uid, "user", text)
    repo.add_message(uid, "assistant", answer)
    send_long(bot, m.chat.id, answer, lang=lang)
