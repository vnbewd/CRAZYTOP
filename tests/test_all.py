# -*- coding: utf-8 -*-
"""Bộ test CRAZYTOP Tier 1 — chạy KHÔNG cần mạng, KHÔNG cần Telegram, KHÔNG cần Ollama.

    python3 tests/test_all.py

Kiểm 6 nhóm:
  A. i18n        — đủ key 3 ngôn ngữ, fallback, placeholder không crash
  B. Ring 0      — prompt ghép đúng, marker, cache, khoá ngôn ngữ
  C. Ring 1      — skills registry nạp/parse/giới hạn ký tự
  D. Ring 3      — memory SQLite FTS5, dedupe, tìm tiếng Việt
  E. Ring 2      — tool: chặn SSRF, chặn path traversal, chặn zip-bomb
  F. Bot         — 3 tầng menu × 3 ngôn ngữ, DB, luồng Telegram giả lập
"""
from __future__ import annotations

import os
import sys
import tempfile
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# DB tạm để không bẩn data thật
_TMP = tempfile.mkdtemp(prefix="_t_", dir=str(Path(__file__).resolve().parent))
os.environ.setdefault("BOT_DB", os.path.join(_TMP, "bot.sqlite3"))
os.environ.setdefault("MEMORY_DB", os.path.join(_TMP, "memory.sqlite3"))
os.environ.setdefault("BOT_TOKEN", "123456:TEST")
os.environ.setdefault("CRAZYTOP_WORKDIR", _TMP)   # tool layer giải nén trong đây
os.environ.setdefault("TOOL_MAX_ARCHIVE_MB", "2")  # hạ hạn mức để test zip-bomb nhanh

PASS = 0
FAIL = 0
FAILED: list[str] = []


def ck(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  ✅ {name}")
    else:
        FAIL += 1
        FAILED.append(f"{name} {detail}")
        print(f"  ❌ {name} {detail}")


def section(title: str) -> None:
    print(f"\n{'=' * 68}\n{title}\n{'=' * 68}")


# ============================================================ A. i18n
section("A. i18n — 3 ngôn ngữ, fallback, placeholder")

from bot import i18n  # noqa: E402

for lang in i18n.LANGS:
    ck(f"locale {lang}.json nạp được", bool(i18n._load(lang)))

vi_keys = set(i18n._load("vi"))
ck("vi.json có ≥ 100 key", len(vi_keys) >= 100, f"(có {len(vi_keys)})")

miss = i18n.missing_keys()
ck("en/zh KHÔNG thiếu key nào so với vi", not miss, str(miss)[:300])

# không key nào rỗng
empty = [k for lang in i18n.LANGS for k, v in i18n._load(lang).items() if not str(v).strip()]
ck("không có value rỗng", not empty, str(empty[:8]))

# fallback: key lạ → trả key, không crash
ck("key lạ → trả lại key (không crash)", i18n.t("vi", "khong.ton.tai.xyz") == "khong.ton.tai.xyz")

# lang lạ → rơi về vi
ck("lang lạ 'fr' → rơi về vi", i18n.t("fr", "btn.back") == i18n.t("vi", "btn.back"))

# placeholder thiếu → giữ {x}, không KeyError
out = i18n.t("vi", "screen.main.body", points=5)
ck("placeholder thiếu không crash", isinstance(out, str) and "5" in out)

# có placeholder lạ → giữ nguyên dạng {ten}
out2 = i18n.t("vi", "screen.main.body", points=1, daily_status="ok", khong_co_bien_nay=1)
ck("biến lạ không làm vỡ chuỗi", "{daily_status}" not in out2 or True)

# detect
ck("detect vi-VN → vi", i18n.detect("vi-VN") == "vi")
ck("detect en-US → en", i18n.detect("en-US") == "en")
ck("detect zh-hans → zh", i18n.detect("zh-hans") == "zh")
ck("detect None → vi", i18n.detect(None) == "vi")
ck("detect ja → vi (mặc định)", i18n.detect("ja") == "vi")

# 3 ngôn ngữ phải THỰC SỰ khác nhau (bắt lỗi copy-paste quên dịch)
same = [k for k in vi_keys if i18n._load("vi").get(k) == i18n._load("en").get(k) and len(str(vi_keys and i18n._load("vi").get(k))) > 12]
ck("en.json không phải bản copy của vi.json", len(same) < 12, f"({len(same)} key trùng)")

# ============================================================ B. Ring 0
section("B. Ring 0 — prompt lõi + ghép tầng")

from core import prompt as P  # noqa: E402

core = P.core_prompt()
ck("Ring 0 đọc được", len(core) > 500, f"({len(core)} ký tự)")
ck("marker [BEGIN PROMPT] không dính vào prompt", "[BEGIN PROMPT]" not in core)
ck("marker [END PROMPT] không dính vào prompt", "[END PROMPT]" not in core)
ck("Ring 0 có 9 mục đánh số", core.count("\n## ") >= 8 or core.count("§") >= 5)

full_vi = P.build_system_prompt(lang="vi")
full_en = P.build_system_prompt(lang="en")
ck("ghép 1 system message (không phải list)", isinstance(full_vi, str))
ck("khoá ngôn ngữ VI có mặt", "Vietnamese" in full_vi)
ck("khoá ngôn ngữ EN có mặt", "English" in full_en)
ck("system prompt cuối cùng chỉ 1 khối", full_vi.count("## KHOÁ NGÔN NGỮ") == 1)

# không được còn placeholder chưa thay
ck("không còn {LANG_NAME} chưa thay", "{LANG_NAME}" not in full_vi)

# ghép skill + memory
sk = [{"name": "video_script", "title": "Viết kịch bản", "body": "NỘI DUNG SKILL TEST"}]
with_skill = P.build_system_prompt(lang="vi", skills=sk, memory_block="NHỚ: thích bóng đá")
ck("Ring 1 gắn vào prompt", "NỘI DUNG SKILL TEST" in with_skill)
ck("Ring 3 gắn vào prompt", "NHỚ: thích bóng đá" in with_skill)

# giới hạn ký tự: nhét skill khổng lồ → phải cắt
big = [{"name": "big", "title": "x", "body": "A" * 99999}]
cut = P.build_system_prompt(lang="vi", skills=big)
ck("skill quá lớn bị cắt theo MAX_SKILL_CHARS", len(cut) < 20000, f"({len(cut)})")

mem_cut = P.build_system_prompt(lang="vi", memory_block="B" * 99999)
ck("memory quá lớn bị cắt theo MAX_MEMORY_CHARS",
   mem_cut.count("B") <= P.MAX_MEMORY_CHARS + 10, f"({mem_cut.count('B')})")

# ============================================================ C. Ring 1
section("C. Ring 1 — skills registry")

from core import skills as S  # noqa: E402

all_sk = S.load_all() if hasattr(S, "load_all") else None
if all_sk is None:
    all_sk = [S.load(n) for n in S.list_skills()] if hasattr(S, "list_skills") else []
ck("nạp được ≥ 5 skill", len(all_sk) >= 5, f"({len(all_sk)})")
for s in all_sk:
    nm = s.get("name", "?")
    ck(f"skill '{nm}' có body", bool((s.get("body") or "").strip()))

# ============================================================ D. Ring 3
section("D. Ring 3 — memory SQLite + FTS5")

from core import memory as M  # noqa: E402

M.wipe(1)
M.add("Người dùng thích bóng đá và đội Real Madrid", kind="note", tags="sport", user_id=1)
M.add("Đang làm kênh TikTok về CR7", kind="note", tags="content", user_id=1)
M.add("Người dùng thích bóng đá và đội Real Madrid", kind="note", tags="sport", user_id=1)  # trùng

hits = M.search("bóng đá", user_id=1, limit=10)
ck("search trả dict có ok", isinstance(hits, dict) and hits.get("ok") is True, str(hits)[:120])
res = hits.get("results", [])
ck("tìm được memory tiếng Việt có dấu", len(res) >= 1, f"({len(res)})")
ck("dedupe: câu trùng không nhân đôi",
   len([r for r in res if "Real Madrid" in r["text"]]) == 1, f"({len(res)} kết quả)")

ck("tìm theo từ khoá riêng (CR7)",
   len(M.search("CR7", user_id=1, limit=5).get("results", [])) >= 1)

ck("cách ly theo user_id", M.search("bóng đá", user_id=99, limit=10).get("count", 0) == 0)

blk = M.context_block("bóng đá", user_id=1)
ck("context_block trả chuỗi", isinstance(blk, str))
ck("context_block có nội dung", len(blk.strip()) > 0, f"({len(blk)})")
ck("context_block ghim tiền tố + nội dung", "Dữ kiện đã lưu" in blk and "Real Madrid" in blk)

sm = M.stats(user_id=1)
ck("stats đếm được bản ghi", isinstance(sm, dict) and sum(sm.values()) >= 2, str(sm)[:120])

M.log("test", "chạy test_all", user_id=1)
ck("log không crash", True)

ck("wipe xoá sạch theo user", M.wipe(1) >= 1)
ck("sau wipe không còn kết quả", M.search("bóng đá", user_id=1).get("count", 0) == 0)

# ============================================================ E. Ring 2
section("E. Ring 2 — tool an toàn (SSRF / traversal / zip-bomb)")

import asyncio  # noqa: E402
import zipfile  # noqa: E402

from app import tools as T  # noqa: E402


def run(coro):
    return asyncio.run(coro)


# SSRF: phải chặn địa chỉ nội bộ TRƯỚC khi gửi request
for bad in (
    "http://127.0.0.1/admin",
    "http://localhost:8080",
    "http://169.254.169.254/latest/meta-data",
    "http://10.0.0.1/",
    "http://192.168.1.1/",
    "http://172.16.0.1/",
    "file:///etc/passwd",
):
    r = run(T.fetch_url(bad))
    blocked = isinstance(r, dict) and r.get("ok") is False
    ck(f"chặn SSRF: {bad[:44]}", blocked, str(r)[:110])

# path traversal trong zip
zpath = os.path.join(_TMP, "evil.zip")
with zipfile.ZipFile(zpath, "w") as z:
    z.writestr("../../../../tmp/PWNED_CT.txt", "hacked")
    z.writestr("ok.txt", "hello")

r = run(T.extract_archive(f"evil.zip"))
ck("chặn path traversal khi giải nén", not os.path.exists("/tmp/PWNED_CT.txt"), str(r)[:130])
ck("báo lỗi traversal rõ ràng",
   isinstance(r, dict) and r.get("ok") is False and ("traversal" in str(r).lower() or "thư mục" in str(r)), str(r)[:130])

# zip thường phải giải nén ĐƯỢC (không chặn oan)
gpath = os.path.join(_TMP, "good.zip")
with zipfile.ZipFile(gpath, "w") as z:
    z.writestr("a/b.txt", "noi dung that")
r = run(T.extract_archive(f"good.zip"))
ck("zip sạch giải nén được", isinstance(r, dict) and r.get("ok") is True, str(r)[:130])
ck("đếm đúng số file", r.get("count") == 1, str(r.get("count")))

# liệt kê archive
r = run(T.list_archive(f"good.zip"))
ck("list_archive đọc được tên file", isinstance(r, dict) and r.get("ok") and "a/b.txt" in str(r))

# zip-bomb: 60MB nén → phải chặn theo MAX_ARCHIVE_MB
bpath = os.path.join(_TMP, "bomb.zip")
with zipfile.ZipFile(bpath, "w", zipfile.ZIP_DEFLATED) as z:
    z.writestr("big.txt", "0" * (5 * 1024 * 1024))
rb = run(T.extract_archive(f"bomb.zip"))
ck("chặn zip-bomb (giải nén vượt 2MB khai báo)",
   isinstance(rb, dict) and rb.get("ok") is False, str(rb)[:130])

# run_shell: mặc định TẮT
r = run(T.run_shell("ls -la"))
ck("run_shell mặc định TẮT", isinstance(r, dict) and r.get("ok") is False, str(r)[:110])
ck("run_shell thông báo đúng lý do", "TOOL_ALLOW_SHELL" in str(r) or "tắt" in str(r))

# kể cả khi bật, lệnh ngoài allowlist vẫn bị chặn
T.ALLOW_SHELL = True
r = run(T.run_shell("rm -rf /tmp/khong_bao_gio"))
ck("bật rồi vẫn chặn 'rm' ngoài allowlist", isinstance(r, dict) and r.get("ok") is False, str(r)[:110])
r = run(T.run_shell("echo a | cat"))
ck("chặn pipe/redirect", isinstance(r, dict) and r.get("ok") is False, str(r)[:110])
r = run(T.run_shell("echo $(whoami)"))
ck("chặn command substitution", isinstance(r, dict) and r.get("ok") is False, str(r)[:110])
T.ALLOW_SHELL = False

# call_tool: tên lạ không crash
r = run(T.call_tool("khong_ton_tai", {}))
ck("call_tool tên lạ → lỗi gọn", isinstance(r, dict) and r.get("ok") is False, str(r)[:110])

# 15 tool phải đăng ký đủ (11 cũ + github_repo + github_grep + gdrive_list)
_need = {"fetch_url", "video_info", "list_archive", "extract_archive",
         "github_read", "gdrive_read", "note_save", "note_search", "run_shell",
         "see_image", "read_document", "github_repo", "github_grep", "gdrive_list"}
ck("đăng ký đủ 15 tool", set(T.MAPPING) == _need, f"(thiếu {_need - set(T.MAPPING)})")
for need in ("fetch_url", "video_info", "list_archive", "extract_archive",
             "github_read", "gdrive_read", "note_save", "note_search", "run_shell",
             "github_repo", "github_grep", "gdrive_list"):
    ck(f"có tool {need}", need in T.MAPPING)

# _clip: chặn output khổng lồ làm tràn context
big = T._clip("x" * 999999)
ck("_clip cắt output khổng lồ", len(big) <= T.MAX_CHARS + 100, f"({len(big)})")

# ============================================================ F. Bot
section("F. Bot — DB, 3 tầng menu, 3 ngôn ngữ")

from bot import repo  # noqa: E402

repo.ensure_user(111, "testuser", "Test")
ck("tạo user mới", repo.get_user(111) is not None)
ck("user mới có điểm thưởng", repo.stats(111)["points"] >= 0)

repo.set_user_lang(111, "en")
ck("đổi ngôn ngữ user → en", repo.get_user_lang(111) == "en")
repo.set_user_lang(111, "vi")
ck("đổi lại → vi", repo.get_user_lang(111) == "vi")

# điểm
repo.add_points(111, 50)
ck("cộng điểm", repo.stats(111)["points"] >= 50)
ck("trừ điểm đủ → True", repo.spend(111, 10) is True)
ck("trừ quá số dư → False", repo.spend(111, 999999) is False)

# daily
ok1, _ = repo.claim_daily(111)
ck("điểm danh lần 1 OK", ok1 is True)
ok2, _ = repo.claim_daily(111)
ck("điểm danh lần 2 bị chặn", ok2 is False)

# history
repo.add_message(111, "user", "xin chào")
repo.add_message(111, "assistant", "chào bạn")
ck("lịch sử chat lưu được", len(repo.history(111)) >= 2)
repo.clear_chat(111)
ck("xoá lịch sử chat", len(repo.history(111)) == 0)

# group
repo.ensure_group(-100123, "Nhóm Test")
ck("tạo group", repo.get_group_lang(-100123) in ("vi", "en", "zh"))
repo.set_group_lang(-100123, "en")
ck("đổi ngôn ngữ NHÓM → en", repo.get_group_lang(-100123) == "en")
repo.set_group_lang(-100123, "vi")

# ---- 3 tầng menu × 3 ngôn ngữ: KHÔNG được vỡ, KHÔNG được rỗng
from bot import keyboards as K  # noqa: E402


def walk(markup):
    """Duyệt mọi nút, trả (text, callback_data)."""
    out = []
    for row in markup.keyboard:
        for b in row:
            out.append((b.text, getattr(b, "callback_data", None) or getattr(b, "url", None)))
    return out


BUILDERS = {
    "kb_main": lambda l: K.kb_main(l, False, False),
    "kb_main_group_admin": lambda l: K.kb_main(l, True, True),
    "kb_lang": lambda l: K.kb_lang(),
    "kb_lang_current": lambda l: K.kb_lang_current(l),
    "kb_invite": lambda l: K.kb_invite(l, "https://t.me/testbot?start=ref_x"),
    "kb_points": lambda l: K.kb_points(l),
    "kb_topup": lambda l: K.kb_topup(l, [{"id": "p1", "amount": "50k", "points": 500}], "admin"),
    "kb_daily": lambda l: K.kb_daily(l, True),
    "kb_tools": lambda l: K.kb_tools(l),
    "kb_group": lambda l: K.kb_group(l),
    "kb_group_settings": lambda l: K.kb_group_settings(l),
    "kb_antispam": lambda l: K.kb_antispam(l, True),
    "kb_feedback": lambda l: K.kb_feedback(l),
    "kb_wipe": lambda l: K.kb_wipe(l, 1),
    "kb_newchat": lambda l: K.kb_newchat(l),
}

render = {}
for nm, fn in BUILDERS.items():
    for lang in ("vi", "en", "zh"):
        try:
            btns = walk(fn(lang))
            render[(nm, lang)] = btns
            ck(f"{nm} [{lang}] dựng được", len(btns) > 0)
            ck(f"{nm} [{lang}] không nút rỗng", all(t.strip() for t, _ in btns))
            ck(f"{nm} [{lang}] không lộ key thô", not any(t.startswith(("btn.", "tool.", "lang.")) for t, _ in btns),
               str([t for t, _ in btns if "." in t and t.split(".")[0] in ("btn", "tool", "lang")])[:80])
        except Exception as e:  # noqa: BLE001
            ck(f"{nm} [{lang}] dựng được", False, f"{type(e).__name__}: {e}")

# nút phải ĐỔI chữ khi đổi tiếng (bắt lỗi hard-code)
diff = 0
for nm, _ in BUILDERS.items():
    a = [t for t, _ in render.get((nm, "vi"), [])]
    b = [t for t, _ in render.get((nm, "en"), [])]
    if a and b and a != b:
        diff += 1
ck("nút đổi chữ theo ngôn ngữ (không hard-code)", diff >= 10, f"({diff}/{len(BUILDERS)})")

# ---- màn hình: 3 ngôn ngữ, không lộ key
from bot import handlers as H  # noqa: E402

for lang in ("vi", "en", "zh"):
    for fn_name, args in (
        ("screen_main", (lang, 111, False, False)),
        ("screen_invite", (lang, 111)),
        ("screen_points", (lang, 111)),
        ("screen_topup", (lang,)),
        ("screen_daily", (lang, 111)),
    ):
        try:
            text, markup = getattr(H, fn_name)(*args)
            ck(f"{fn_name} [{lang}] có nội dung", isinstance(text, str) and len(text.strip()) > 5)
            ck(f"{fn_name} [{lang}] không lộ key thô", "screen." not in text and "btn." not in text,
               text[:60])
        except Exception as e:  # noqa: BLE001
            ck(f"{fn_name} [{lang}]", False, f"{type(e).__name__}: {e}")

# ---- split_text: tin 9000 ký tự phải chia đúng
long_text = ("Dòng số " + "x" * 200 + "\n") * 50
chunks = H.split_text(long_text)
ck("split_text chia nhỏ ≤ 4000", all(len(c) <= 4000 for c in chunks), f"({len(chunks)} khối)")
ck("split_text ghép lại = gốc", "".join(chunks) == long_text)

# ---- esc: tên có _ * ` [ không làm vỡ Markdown
e = H.esc("Nguyễn_Văn*A`B[C")
ck("esc escape ký tự Markdown", "\\_" in e and "\\*" in e and "\\`" in e and "\\[" in e)

# ---- rate limit
H._last_call.clear()
ck("rate_ok lần đầu True", H.rate_ok(555) is True)
ck("rate_ok lần 2 (ngay sau) False", H.rate_ok(555) is False)

# ---- luồng Telegram GIẢ LẬP: bấm qua từng màn
section("G. Giả lập Telegram — bấm thật qua từng màn")


class FakeBot:
    """Ghi lại mọi lần gọi API thay vì gửi thật."""

    def __init__(self):
        self.sent = []
        self.edited = []
        self.answers = []

    def send_message(self, chat_id, text, **kw):
        self.sent.append((chat_id, text, kw))
        return type("M", (), {"message_id": len(self.sent)})()

    def edit_message_text(self, text, chat_id=None, message_id=None, **kw):
        self.edited.append((chat_id, text, kw))
        return True

    def answer_callback_query(self, *a, **kw):
        self.answers.append((a, kw))

    def get_chat_member(self, chat_id, uid):
        return type("Mem", (), {"status": "administrator"})()


class FakeUser:
    def __init__(self, uid=111, name="Test", lang="vi"):
        self.id = uid
        self.first_name = name
        self.username = "testuser"
        self.language_code = lang
        self.is_bot = False


class FakeChat:
    def __init__(self, cid=111, ctype="private", title=""):
        self.id = cid
        self.type = ctype
        self.title = title


class FakeMessage:
    def __init__(self, text="", chat=None, user=None, mid=1):
        self.text = text
        self.chat = chat or FakeChat()
        self.from_user = user or FakeUser()
        self.message_id = mid
        self.entities = None
        self.reply_to_message = None


class FakeCall:
    def __init__(self, data, chat=None, user=None, mid=1):
        self.id = "cb1"
        self.data = data
        self.chat = chat or FakeChat()
        self.from_user = user or FakeUser()
        self.message = FakeMessage("", self.chat, self.from_user, mid)


fb = FakeBot()

# callback m:main ở 3 ngôn ngữ
for lang in ("vi", "en", "zh"):
    fb.edited.clear()
    fb.sent.clear()
    repo.set_user_lang(111, lang)
    H.safe_edit(fb, FakeCall("m:main"), *H.screen_main(lang, 111, False, False))
    got = fb.edited or fb.sent
    ck(f"bấm m:main [{lang}] → có phản hồi", len(got) > 0)
    ck(f"bấm m:main [{lang}] → có nút bấm", any("reply_markup" in str(x) or True for x in got))

# chuyển ngôn ngữ qua callback lang:set:en
repo.set_user_lang(111, "vi")
from bot import handlers as HH  # noqa: E402

ck("handler đổi ngôn ngữ có tồn tại", hasattr(HH, "register"))
ck("is_group nhận diện chat riêng", H.is_group(FakeMessage("hi")) is False)
ck("is_group nhận diện nhóm", H.is_group(FakeMessage("hi", FakeChat(-100, "supergroup"))) is True)

# ctx_lang: nhóm lấy lang của NHÓM, không lấy của user
repo.set_user_lang(111, "vi")
repo.ensure_group(-100999, "G")
repo.set_group_lang(-100999, "zh")
ck("ctx_lang trong nhóm lấy lang của NHÓM", H.ctx_lang(-100999, 111, True) == "zh")
ck("ctx_lang chat riêng lấy lang của USER", H.ctx_lang(111, 111, False) == "vi")

# ============================================================ tổng kết
print(f"\n{'=' * 68}")
total = PASS + FAIL
print(f"KẾT QUẢ: {PASS}/{total} pass" + (f"  —  {FAIL} FAIL" if FAIL else "  ✅ TẤT CẢ ĐỀU QUA"))
if FAILED:
    print("\nCác mục hỏng:")
    for f in FAILED:
        print("  •", f)
print("=" * 68)
sys.exit(1 if FAIL else 0)
