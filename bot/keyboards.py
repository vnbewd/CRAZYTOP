# -*- coding: utf-8 -*-
"""Bàn phím inline — MỌI chữ đều đi qua t(lang, ...). Không hard-code.

Bẫy hay gặp: đổi ngôn ngữ mà quên dựng lại keyboard → chữ đổi, NÚT vẫn tiếng cũ.
Vì vậy mọi hàm ở đây đều nhận lang và được gọi lại mỗi lần render.
"""
from __future__ import annotations

from urllib.parse import quote

from telebot.types import InlineKeyboardButton as B
from telebot.types import InlineKeyboardMarkup as M

from .i18n import t


def _btn(lang: str, key: str, data: str) -> B:
    return B(t(lang, key), callback_data=data)


def kb_lang() -> M:
    m = M()
    m.row(B(t("vi", "lang.vi"), callback_data="lang:set:vi"),
          B(t("en", "lang.en"), callback_data="lang:set:en"),
          B(t("zh", "lang.zh"), callback_data="lang:set:zh"))
    return m


def kb_lang_current(lang: str, is_group: bool = False) -> M:
    m = M()
    row = []
    for code in ("vi", "en", "zh"):
        mark = "✅ " if code == lang else ""
        data = "noop" if code == lang else f"lang:set:{code}"
        row.append(B(mark + t(lang, f"lang.{code}"), callback_data=data))
    m.row(*row)
    m.row(_btn(lang, "btn.back", "m:main"))
    return m


def kb_main(lang: str, is_group: bool = False, is_admin: bool = False) -> M:
    m = M()
    m.row(_btn(lang, "btn.invite", "m:invite"), _btn(lang, "btn.points", "m:points"))
    m.row(_btn(lang, "btn.topup", "m:topup"), _btn(lang, "btn.daily", "m:daily"))
    if is_group and is_admin:
        m.row(_btn(lang, "btn.tools", "m:tools"), _btn(lang, "btn.group", "m:group"))
    else:
        m.row(_btn(lang, "btn.tools", "m:tools"))
    m.row(_btn(lang, "btn.newchat", "m:newchat"), _btn(lang, "btn.lang", "m:lang"))
    m.row(_btn(lang, "btn.feedback", "m:feedback"))
    m.row(_btn(lang, "btn.wipe", "m:wipe"))
    return m


def kb_back(lang: str) -> M:
    m = M()
    m.row(_btn(lang, "btn.back", "m:main"))
    return m


def kb_cancel(lang: str, target: str = "m:main") -> M:
    m = M()
    m.row(B(t(lang, "btn.cancel"), callback_data=target))
    return m


def kb_invite(lang: str, link: str) -> M:
    m = M()
    share = f"https://t.me/share/url?url={quote(link, safe='')}&text={quote('CrazyTop — trợ lý AI', safe='')}"
    m.row(B(t(lang, "btn.copy"), callback_data="act:copy:invite"), B(t(lang, "btn.share"), url=share))
    m.row(_btn(lang, "btn.back", "m:main"))
    return m


def kb_points(lang: str) -> M:
    m = M()
    m.row(_btn(lang, "btn.topup", "m:topup"), _btn(lang, "btn.claim", "m:daily"))
    m.row(_btn(lang, "btn.back", "m:main"))
    return m


def kb_topup(lang: str, packages: list[dict], admin_username: str = "") -> M:
    m = M()
    for p in packages:
        m.row(B(f"{p['amount']} → {p['points']}", callback_data=f"act:topup:{p['id']}"))
    if admin_username:
        m.row(B(t(lang, "btn.contact_admin"), url=f"https://t.me/{admin_username.lstrip('@')}"))
    m.row(_btn(lang, "btn.back", "m:main"))
    return m


def kb_daily(lang: str, can_claim: bool) -> M:
    m = M()
    if can_claim:
        m.row(_btn(lang, "btn.claim", "act:daily:claim"))
    m.row(_btn(lang, "btn.back", "m:main"))
    return m


def kb_newchat(lang: str) -> M:
    m = M()
    m.row(_btn(lang, "btn.newchat_ok", "act:newchat:yes"), _btn(lang, "btn.cancel", "m:main"))
    return m


def kb_wipe(lang: str, step: int = 1) -> M:
    m = M()
    key = "btn.wipe_ok" if step == 1 else "btn.wipe_really"
    m.row(_btn(lang, key, "act:wipe:confirm"), _btn(lang, "btn.cancel", "m:main"))
    return m


def kb_feedback(lang: str) -> M:
    m = M()
    m.row(_btn(lang, "btn.write", "act:feedback:start"))
    m.row(_btn(lang, "btn.back", "m:main"))
    return m


def kb_tools(lang: str) -> M:
    m = M()
    m.row(_btn(lang, "tool.summarize", "act:tool:summarize"), _btn(lang, "tool.translate", "act:tool:translate"))
    m.row(_btn(lang, "tool.rewrite", "act:tool:rewrite"), _btn(lang, "tool.lookup", "act:tool:lookup"))
    m.row(_btn(lang, "btn.back", "m:main"))
    return m


def kb_group(lang: str) -> M:
    m = M()
    m.row(_btn(lang, "btn.settings", "m:group"), _btn(lang, "btn.welcome", "g:welcome"))
    m.row(_btn(lang, "btn.rules", "g:rules"), _btn(lang, "btn.banwords", "g:banwords"))
    m.row(_btn(lang, "btn.antispam", "g:antispam"), _btn(lang, "btn.stats", "g:stats"))
    m.row(_btn(lang, "btn.group_lang", "g:lang"))
    m.row(_btn(lang, "btn.back", "m:main"))
    return m


def kb_group_settings(lang: str) -> M:
    m = M()
    m.row(_btn(lang, "btn.welcome", "g:welcome"), _btn(lang, "btn.rules", "g:rules"))
    m.row(_btn(lang, "btn.banwords", "g:banwords"), _btn(lang, "btn.antispam", "g:antispam"))
    m.row(_btn(lang, "btn.stats", "g:stats"), _btn(lang, "btn.group_lang", "g:lang"))
    m.row(_btn(lang, "btn.back", "m:main"))
    return m


def kb_antispam(lang: str, is_on: bool) -> M:
    m = M()
    label = t(lang, "group.antispam.on") if is_on else t(lang, "group.antispam.off")
    m.row(B(label + " ⇄", callback_data="act:antispam:toggle"))
    m.row(_btn(lang, "btn.back", "m:group"))
    return m
