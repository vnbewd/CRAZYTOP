# -*- coding: utf-8 -*-
"""i18n — trái tim của bộ đa ngôn ngữ.

Quy tắc:
- Thiếu key ở ngôn ngữ phụ → tự rơi về 'vi'.
- Thiếu cả ở 'vi' → trả về key (để dev thấy, KHÔNG bao giờ hiện "key.xxx" cho user
  nếu key đó có trong vi.json).
- Thiếu biến trong chuỗi → giữ nguyên `{placeholder}`, không crash bot.

7 chỗ phải dịch (đừng bỏ sót):
  1 chữ trên nút  2 nội dung tin nhắn  3 toast  4 thông báo lỗi
  5 /start /help  6 câu trả lời của AI  7 menu trong nhóm (groups.lang)
"""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path

log = logging.getLogger(__name__)

LANGS = ("vi", "en", "zh")
DEFAULT_LANG = "vi"
LANG_NAME = {"vi": "Vietnamese", "en": "English", "zh": "Simplified Chinese"}
_DIR = Path(__file__).with_name("locales")
_CACHE: dict[str, dict] = {}


def _load(lang: str) -> dict:
    if lang not in _CACHE:
        path = _DIR / f"{lang}.json"
        try:
            _CACHE[lang] = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            log.error("Thiếu file locale: %s", path)
            _CACHE[lang] = {}
        except json.JSONDecodeError as e:
            log.error("locale %s sai JSON: %s", lang, e)
            _CACHE[lang] = {}
    return _CACHE[lang]


class _SafeDict(dict):
    def __missing__(self, key):  # giữ nguyên {key} thay vì ném KeyError
        return "{" + key + "}"


def t(lang: str, msg_key: str, **kw) -> str:
    """Dịch key sang lang. Không bao giờ crash, không bao giờ trả None.

    Tham số thứ 2 cố ý KHÔNG tên là `key` để chỗ gọi còn truyền được `key=...`
    (vd `t(lang, "policy.saved", key="privacy.cccd", value="deny")`).
    """
    if lang not in LANGS:
        lang = DEFAULT_LANG
    text = _load(lang).get(msg_key)
    if text is None:
        text = _load(DEFAULT_LANG).get(msg_key)
    if text is None:
        log.warning("Thiếu key i18n: %s", msg_key)
        return msg_key
    if not kw:
        return text
    try:
        return text.format_map(_SafeDict(**kw))
    except (KeyError, IndexError, ValueError):
        return text


def lang_name(lang: str) -> str:
    return t(lang, f"lang.name.{lang}" if lang in LANGS else "lang.name.vi")


def detect(tg_code: str | None) -> str:
    """Đoán lang từ language_code của Telegram: vi* / en* / zh* → còn lại vi."""
    if not tg_code:
        return DEFAULT_LANG
    c = str(tg_code).lower()
    if c.startswith("vi"):
        return "vi"
    if c.startswith("en"):
        return "en"
    if c.startswith("zh"):
        return "zh"
    return DEFAULT_LANG


def missing_keys() -> dict[str, list[str]]:
    """Kiểm tra 3 file locale có đủ bộ key giống nhau không. Dùng lúc khởi động."""
    base = set(_load(DEFAULT_LANG))
    out = {}
    for lang in LANGS:
        if lang == DEFAULT_LANG:
            continue
        lack = sorted(base - set(_load(lang)))
        if lack:
            out[lang] = lack
    return out


def startup_check() -> None:
    miss = missing_keys()
    for lang, keys in miss.items():
        log.warning("locale %s thiếu %d key: %s", lang, len(keys), ", ".join(keys[:6]))
    if not miss:
        log.info("i18n OK — %d key × %d ngôn ngữ", len(_load(DEFAULT_LANG)), len(LANGS))
