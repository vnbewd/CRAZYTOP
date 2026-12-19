# -*- coding: utf-8 -*-
"""Dạy bot thông tin người khác (/teach) + lệnh chủ (/who, /policy) — v3.1.

Vì sao tách file: handler trong handlers.py đã ~1000 dòng, nhét thêm state machine
vào đó sẽ không đọc nổi. File này KHÔNG import bot.handlers (tránh vòng lặp import),
chỉ dùng i18n + repo + core.policy + core.auth.

Luồng /teach:
    /teach                  → hỏi tên gọi trước, rồi lần lượt từng trường
    /teach Lan | cccd=...   → điền sẵn, chỉ hỏi những trường còn thiếu
    /teach Lan              → đặt tên, hỏi tiếp các trường

Mọi trường đều phải qua core.policy: trường bị `deny` thì KHÔNG lưu, và bot nói
rõ là do chính sách chứ không lặng lẽ bỏ.
"""
from __future__ import annotations

import logging

from telebot.types import Message

from core import policy as pol
from core.auth import admin_ids, is_admin, is_owner, owner_id

from .i18n import t

log = logging.getLogger(__name__)

# Thứ tự hỏi. (tên cột, khóa i18n, bí danh người dùng hay gõ)
FIELDS: list[tuple[str, str, tuple[str, ...]]] = [
    ("full_name", "teach.f.full_name", ("ten", "ho ten", "fullname", "name")),
    ("dob", "teach.f.dob", ("ngay sinh", "sinh", "birthday", "birth")),
    ("cccd", "teach.f.cccd", ("cmnd", "can cuoc", "căn cước", "id")),
    ("phone", "teach.f.phone", ("sdt", "so dien thoai", "điện thoại", "dien thoai", "tel")),
    ("address", "teach.f.address", ("dia chi", "địa chỉ", "addr")),
    ("note", "teach.f.note", ("ghi chu", "ghi chú", "note")),
]

FIELD_KEYS = {f[0]: f[1] for f in FIELDS}
ALIASES = {a: f[0] for f in FIELDS for a in (f[0],) + f[2]}

SKIP = {"-", "bo qua", "bỏ qua", "skip", "0"}
YES = {"ok", "oke", "yes", "y", "co", "có", "dung", "đúng", "luu", "lưu", "u", "ừ"}
NO = {"khong", "không", "no", "n", "huy", "hủy", "thoi", "thôi"}


def _allowed(field: str) -> bool:
    return pol.field_allowed(field)


def _allowed_fields() -> list[tuple[str, str, tuple[str, ...]]]:
    return [f for f in FIELDS if _allowed(f[0])]


def _label(lang: str, field: str) -> str:
    return t(lang, FIELD_KEYS.get(field, "teach.f.note"))


# ---------------------------------------------------------------- render

def _summary(lang: str, name: str, values: dict[str, str]) -> str:
    lines = [t(lang, "teach.summary_title", name=name)]
    for field, key, _ in FIELDS:
        if field not in values:
            continue
        if not _allowed(field):
            lines.append(f"• {t(lang, key)}: {t(lang, 'teach.blocked_short')}")
            continue
        lines.append(f"• {t(lang, key)}: {pol.mask_value(field, values[field])}")
    denied = [t(lang, k) for f, k, _ in FIELDS if f not in values and not _allowed(f)]
    if denied:
        lines.append(t(lang, "teach.blocked_note", fields=", ".join(denied)))
    return "\n".join(lines)


def _parse_inline(text: str) -> tuple[str, dict[str, str]]:
    """`Lan | cccd=0123 | dob=12/03/1990` → ("Lan", {...}). Chịu được cả `key: value`."""
    parts = [p.strip() for p in text.replace("|", "\n").split("\n") if p.strip()]
    name = ""
    values: dict[str, str] = {}
    for i, part in enumerate(parts):
        low = part.lower()
        sep = "=" if "=" in part else (":" if ":" in part else "")
        if sep:
            k, v = part.split(sep, 1)
            key = ALIASES.get(k.strip().lower())
            if key and v.strip():
                values[key] = v.strip()
                continue
            if key and not v.strip():
                continue
        if i == 0 and not name:
            name = part  # token đầu không có dấu = → tên gọi
    if not name and values.get("full_name"):
        # `ten=Nam | sdt=...` — người dùng coi "ten" là tên gọi, đừng bắt hỏi lại
        name = values["full_name"]
    return name, values


# ---------------------------------------------------------------- flow

def _ask_next(bot, chat_id: int, uid: int, lang: str, name: str, values: dict[str, str]) -> None:
    """chat_id = nơi trả lời; uid = chủ sở hữu hồ sơ (khác nhau khi dùng trong nhóm)."""
    """Hỏi trường kế tiếp chưa có; hết trường thì sang bước xác nhận."""
    todo = [(f, k, a) for f, k, a in _allowed_fields() if f not in values]
    if not todo:
        if pol.pol_bool("teach.require_confirm", True):
            from . import repo

            repo.set_state(uid, "teach:confirm", {"name": name, "values": values})
            bot.send_message(chat_id, _summary(lang, name, values) + "\n\n" + t(lang, "teach.confirm_q"))
        else:
            _save(bot, chat_id, uid, lang, name, values)
        return

    field, key, _ = todo[0]
    from . import repo

    repo.set_state(uid, "teach:field", {"name": name, "values": values, "field": field})
    bot.send_message(
        chat_id,
        t(lang, "teach.ask_field", name=name, field=t(lang, key), left=len(todo)),
    )


def _save(bot, chat_id: int, uid: int, lang: str, name: str, values: dict[str, str]) -> None:
    from . import repo

    keep = {f: v for f, v in values.items() if _allowed(f)}
    if not keep and not name:
        bot.send_message(chat_id, t(lang, "teach.nothing_saved"))
        return
    rid = repo.person_upsert(uid, name, **keep)
    log.info("teach: lưu hồ sơ #%s (%s trường) cho owner %s", rid, len(keep), uid)
    bot.send_message(
        chat_id,
        t(lang, "teach.saved", name=name, count=len(keep)) + "\n\n" + _summary(lang, name, keep),
    )


def handle_state(bot, m: Message, lang: str, state: str, data: dict) -> bool:
    """Xử lý tin nhắn khi đang trong luồng /teach. Trả True nếu đã xử lý xong."""
    from . import repo

    uid = m.from_user.id
    text = (m.text or "").strip()
    if text.lower().split("@")[0] in ("/huy", "/cancel", "/thoi"):
        repo.clear_state(uid)
        bot.reply_to(m, t(lang, "teach.cancelled"))
        return True
    if not text:
        bot.reply_to(m, t(lang, "teach.need_text"))
        return True

    if state == "teach:name":
        repo.clear_state(uid)
        _ask_next(bot, m.chat.id, uid, lang, text, {})
        return True

    if state == "teach:field":
        field = str(data.get("field") or "")
        values = dict(data.get("values") or {})
        name = str(data.get("name") or "")
        repo.clear_state(uid)
        if text.lower() not in SKIP:
            if not _allowed(field):
                bot.reply_to(m, t(lang, "teach.blocked", field=_label(lang, field)))
                _ask_next(bot, m.chat.id, uid, lang, name, values)
                return True
            values[field] = text
        _ask_next(bot, m.chat.id, uid, lang, name, values)
        return True

    if state == "teach:confirm":
        repo.clear_state(uid)
        low = text.lower()
        name = str(data.get("name") or "")
        values = dict(data.get("values") or {})
        if low in YES:
            _save(bot, m.chat.id, uid, lang, name, values)
        elif low in NO:
            bot.reply_to(m, t(lang, "teach.cancelled"))
        else:
            repo.set_state(uid, "teach:confirm", data)
            bot.reply_to(m, t(lang, "teach.confirm_retry"))
        return True

    return False


# ---------------------------------------------------------------- commands

def register(bot) -> None:
    from . import repo

    def _whoami_ok(uid: int) -> bool:
        return is_admin(uid)

    @bot.message_handler(commands=["teach", "day"])
    def cmd_teach(m: Message) -> None:
        uid = m.from_user.id
        if not _whoami_ok(uid):
            bot.reply_to(m, t(_lang(uid), "toast.only_admin"))
            return
        lang = _lang(uid)
        arg = (m.text or "").split(maxsplit=1)
        body = arg[1].strip() if len(arg) > 1 else ""
        if not body:
            repo.set_state(uid, "teach:name", {})
            bot.reply_to(m, t(lang, "teach.ask_name"))
            return
        name, values = _parse_inline(body)
        if not name:
            repo.set_state(uid, "teach:name", {})
            bot.reply_to(m, t(lang, "teach.ask_name"))
            return
        _ask_next(bot, m.chat.id, uid, lang, name, values)

    @bot.message_handler(commands=["who"])
    def cmd_who(m: Message) -> None:
        uid = m.from_user.id
        if not _whoami_ok(uid):
            bot.reply_to(m, t(_lang(uid), "toast.only_admin"))
            return
        lang = _lang(uid)
        arg = (m.text or "").split(maxsplit=1)
        q = arg[1].strip() if len(arg) > 1 else ""
        rows = repo.person_search(uid, q, limit=10)
        if not rows:
            bot.reply_to(m, t(lang, "who.empty", q=q or "—"))
            return
        out = [t(lang, "who.title", q=q) if q else t(lang, "who.title_all")]
        for r in rows:
            bits = [f"{t(lang, FIELD_KEYS[f])}: {pol.mask_value(f, r.get(f) or '')}" for f, _, _ in FIELDS if (r.get(f) or "")]
            out.append(f"#{r['id']} {r['name']}" + ("\n   " + "\n   ".join(bits) if bits else ""))
        bot.reply_to(m, "\n".join(out)[:3900])

    @bot.message_handler(commands=["policy", "policy_reset"])
    def cmd_policy(m: Message) -> None:
        uid = m.from_user.id
        lang = _lang(uid)
        if not is_owner(uid):
            # Chưa có chủ trong .env → nói rõ cách bật, đừng để chủ bot đoán
            if owner_id() == 0:
                bot.reply_to(m, t(lang, "policy.no_owner", uid=uid))
            else:
                bot.reply_to(m, t(lang, "policy.owner_only"))
            return
        text = (m.text or "").strip()
        cmd, _, rest = text.partition(" ")
        rest = rest.strip()

        if cmd.lower().endswith("policy_reset") or rest.lower().startswith("reset "):
            key = rest.split(" ", 1)[1].strip() if rest.lower().startswith("reset ") else rest
            if not key:
                bot.reply_to(m, t(lang, "policy.usage"))
                return
            pol.reset_policy(key)
            bot.reply_to(m, t(lang, "policy.reset_done", key=key, value=pol.pol(key, "deny")))
            return

        if not rest:
            rows = pol.all_policies()
            lines = [t(lang, "policy.title"), ""]
            for k in sorted(rows):
                cur = rows[k]
                # Chỉ gắn nhãn cho khoá bật/tắt thật (allow/deny). Khoá số như
                # teach.max_fields=8 mà gắn "chặn" là sai nghĩa.
                if cur in ("allow", "deny"):
                    mark = t(lang, "policy.allowed") if cur == "allow" else t(lang, "policy.denied")
                    lines.append(f"• `{k}` = {cur}  ({mark})")
                else:
                    lines.append(f"• `{k}` = {cur}")
            lines.append("")
            lines.append(t(lang, "policy.usage"))
            bot.reply_to(m, "\n".join(lines)[:3900], parse_mode="Markdown")
            return

        bits = rest.split(maxsplit=1)
        if len(bits) < 2:
            bot.reply_to(m, t(lang, "policy.usage"))
            return
        key, value = bits[0], bits[1].strip()
        res = pol.set_policy(key, value)
        if not res.get("ok"):
            bot.reply_to(m, t(lang, "policy.bad", error=res.get("error", "")))
            return
        bot.reply_to(m, t(lang, "policy.saved", key=key, value=value))

    @bot.message_handler(commands=["policy_list"])
    def cmd_policy_list(m: Message) -> None:
        uid = m.from_user.id
        if not is_owner(uid):
            lang = _lang(uid)
            if owner_id() == 0:
                bot.reply_to(m, t(lang, "policy.no_owner", uid=uid))
            else:
                bot.reply_to(m, t(lang, "policy.owner_only"))
            return
        m.text = "/policy"
        cmd_policy(m)

    log.info("teach handlers registered (owner=%s, admins=%s)", owner_id(), sorted(admin_ids()))


def _lang(uid: int) -> str:
    from .handlers import u_lang  # import trễ: handlers import teach lúc register

    try:
        return u_lang(uid)
    except Exception:  # noqa: BLE001
        return "vi"
