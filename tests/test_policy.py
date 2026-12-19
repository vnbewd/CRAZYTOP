# -*- coding: utf-8 -*-
"""Bộ test v3.1 — phân quyền theo code, chính sách dữ liệu, /teach, /policy, migration.

    python3 tests/test_policy.py

Kiểm 5 nhóm:
  A. auth      — owner/admin/user tính từ ENV, owner_only chặn thật ở tầng code
  B. policy    — mặc định, đặt/đọc/xoá, giá trị sai bị từ chối
  C. mask      — CCCD/SĐT/ngày sinh/tên/địa chỉ luôn bị che khi in
  D. migration — bảng persons cũ thiếu cột được bổ sung, dữ liệu cũ còn nguyên
  E. teach     — parse câu dạy, trường bị deny KHÔNG lưu, /policy chỉ owner
"""
from __future__ import annotations

import asyncio
import os
import sqlite3
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# DB tạm, không bẩn data thật
_TMP = tempfile.mkdtemp(prefix="_p_", dir=str(Path(__file__).resolve().parent))
os.environ["BOT_DB"] = os.path.join(_TMP, "bot.sqlite3")
os.environ["MEMORY_DB"] = os.path.join(_TMP, "memory.sqlite3")
os.environ["BOT_TOKEN"] = "123456:TEST"
os.environ["CRAZYTOP_OWNER_ID"] = "900"
os.environ["CRAZYTOP_ADMIN_IDS"] = "901,902"
os.environ.pop("POLICY_DB", None)

PASS = 0
FAIL = 0
FAILED: list[str] = []


def ck(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  ok  {name}")
    else:
        FAIL += 1
        FAILED.append(name)
        print(f"  FAIL {name}" + (f" — {detail}" if detail else ""))


def section(title: str) -> None:
    print(f"\n--- {title} ---")


from core import auth  # noqa: E402
from core import policy as pol  # noqa: E402
from bot import repo, teach  # noqa: E402
from bot.i18n import t  # noqa: E402

OWNER, ADMIN, USER = 900, 901, 903


class FakeBot:
    def __init__(self):
        self.sent: list[tuple[int, str]] = []
        self.handlers: dict[str, object] = {}

    def send_message(self, chat_id, text, **kw):
        self.sent.append((chat_id, text))
        return type("M", (), {"message_id": len(self.sent)})()

    def reply_to(self, m, text, **kw):
        self.sent.append((m.chat.id, text))
        return type("M", (), {"message_id": len(self.sent)})()

    def message_handler(self, **kw):
        def deco(fn):
            for cmd in kw.get("commands", []):
                self.handlers[cmd] = fn
            return fn
        return deco

    def last(self) -> str:
        return self.sent[-1][1] if self.sent else ""


class FakeUser:
    def __init__(self, uid, lang="vi"):
        self.id = uid
        self.first_name = "T"
        self.username = "t"
        self.language_code = lang
        self.is_bot = False


class FakeChat:
    def __init__(self, cid):
        self.id = cid
        self.type = "private"
        self.title = ""


class FakeMessage:
    """Tin nhắn giả — có cả reply_to và reply_text để auth._reply trả lời được."""

    def __init__(self, text="", uid=OWNER, cid=None):
        self.text = text
        self.replied: list[str] = []
        self.from_user = FakeUser(uid)
        self.chat = FakeChat(cid if cid is not None else uid)
        self.message_id = 1
        self.entities = None
        self.reply_to_message = None

    def reply_text(self, text, **kw):
        self.replied.append(text)
        return type("M", (), {"message_id": len(self.replied)})()

    def reply_to(self, m, text=None, **kw):
        # telebot: reply_to(message, text) — nhưng auth gọi reply_to(text)
        self.replied.append(text if text is not None else str(m))
        return type("M", (), {"message_id": len(self.replied)})()


# ═══════════════════════════════════════════════════════════ A. auth
section("A. Phân quyền theo code (core/auth.py)")
ck("owner theo CRAZYTOP_OWNER_ID", auth.role_of(OWNER) == "owner", auth.role_of(OWNER))
ck("admin theo CRAZYTOP_ADMIN_IDS", auth.role_of(ADMIN) == "admin", auth.role_of(ADMIN))
ck("người lạ = user", auth.role_of(USER) == "user", auth.role_of(USER))
ck("uid rỗng = user", auth.role_of(None) == "user", auth.role_of(None))
ck("is_owner(admin) = False", auth.is_owner(ADMIN) is False)
ck("is_admin(owner) = True", auth.is_admin(OWNER) is True)
ck("is_admin(user) = False", auth.is_admin(USER) is False)


async def _call_owner_only(uid: int) -> tuple[bool, str]:
    """Gọi handler bọc owner_only; trả (handler có chạy không, câu trả lời)."""
    ran = {"v": False}

    @auth.owner_only
    async def handler(update, ctx):
        ran["v"] = True

    m = FakeMessage("/x", uid=uid)
    res = handler(m, None)
    if asyncio.iscoroutine(res):
        await res
    return ran["v"], (m.replied[-1] if m.replied else "")


ran_owner, _ = asyncio.run(_call_owner_only(OWNER))
ck("owner_only: chủ bot đi qua", ran_owner is True)
ran_user, msg_user = asyncio.run(_call_owner_only(USER))
ck("owner_only: người lạ bị chặn TRƯỚC khi vào handler", ran_user is False)
ck("owner_only: người lạ nhận câu từ chối", auth.deny_text() in msg_user, msg_user)


# ═══════════════════════════════════════════════════════════ B. policy
section("B. Chính sách dữ liệu (core/policy.py)")
ck("mặc định cho lưu CCCD", pol.pol("privacy.cccd") == "allow")
ck("mặc định KHÔNG cho lưu địa chỉ", pol.pol("privacy.address") == "deny")
ck("key lạ → mặc định deny", pol.pol("privacy.khong_co", "deny") == "deny")
ck("field_allowed(cccd) = True", pol.field_allowed("cccd") is True)
ck("field_allowed(address) = False", pol.field_allowed("address") is False)
ck("pol_int teach.max_fields = 8", pol.pol_int("teach.max_fields") == 8)
ck("pol_bool teach.require_confirm = True", pol.pol_bool("teach.require_confirm") is True)

r = pol.set_policy("privacy.cccd", "deny")
ck("đặt privacy.cccd=deny ok", r["ok"] is True, str(r))
ck("hiệu lực NGAY, không cần restart", pol.field_allowed("cccd") is False)
ck("all_policies thấy giá trị vừa đặt", pol.all_policies()["privacy.cccd"] == "deny")
pol.reset_policy("privacy.cccd")
ck("reset → về mặc định allow", pol.field_allowed("cccd") is True)

bad = pol.set_policy("privacy.dob", "maybe")
ck("giá trị sai bị từ chối", bad["ok"] is False and "allow" in bad["error"], str(bad))
ck("giá trị sai KHÔNG ghi vào DB", pol.pol("privacy.dob") == "allow")
bad2 = pol.set_policy("display.mask", "2")
ck("display.mask chỉ nhận 0/1", bad2["ok"] is False, str(bad2))
bad3 = pol.set_policy("  ", "allow")
ck("thiếu tên chính sách bị chặn", bad3["ok"] is False, str(bad3))


# ═══════════════════════════════════════════════════════════ C. mask
section("C. Che dữ liệu khi in ra (mask)")
m = pol.mask_value("cccd", "012345678901")
ck("CCCD giữ 3 đầu + 3 cuối", m.startswith("012") and m.endswith("901") and "*" in m, m)
ck("CCCD không in nguyên", m != "012345678901")
p = pol.mask_value("phone", "0912345678")
ck("SĐT giữ 3 đầu + 2 cuối", p.startswith("091") and p.endswith("78") and "*" in p, p)
d = pol.mask_value("dob", "12/03/1990")
ck("ngày sinh giấu ngày, giữ tháng/năm", d == "**/03/1990", d)
f = pol.mask_value("full_name", "Nguyen Van An")
ck("họ tên chỉ hở chữ đầu mỗi từ", "Nguyen" in f and "Van" not in f and "An" not in f.replace("Nguyen", ""), f)
a = pol.mask_value("address", "12 Le Loi, Quan 1, TP HCM")
ck("địa chỉ bị cắt ngắn", a.endswith("...") and len(a) < 20, a)
ck("giá trị rỗng trả rỗng", pol.mask_value("cccd", "") == "")
row = pol.mask_row({"cccd": "012345678901", "phone": "0912345678"})
ck("mask_row che cả bản ghi", "*" in row["cccd"] and "*" in row["phone"])

pol.set_policy("display.mask", "0")
ck("display.mask=0 → in nguyên (chủ bot tự chịu)", pol.mask_value("cccd", "012345678901") == "012345678901")
pol.reset_policy("display.mask")
ck("reset display.mask → che lại", "*" in pol.mask_value("cccd", "012345678901"))


# ═══════════════════════════════════════════════════════════ D. migration
section("D. Migration bảng persons (DB cũ thiếu cột)")
old_db = Path(_TMP) / "old.sqlite3"
c = sqlite3.connect(old_db)
c.execute("CREATE TABLE persons (id INTEGER PRIMARY KEY, owner_id INTEGER, name TEXT)")
c.execute("INSERT INTO persons(owner_id, name) VALUES (900, 'Lan cu')")
c.commit()
added = repo._migrate_persons(c)
cols = {r[1] for r in c.execute("PRAGMA table_info(persons)").fetchall()}
ck("thêm đủ cột cccd/full_name/dob", {"cccd", "full_name", "dob"} <= cols, str(sorted(cols)))
ck("thêm cả phone/address/note/created/updated",
   {"phone", "address", "note", "created", "updated"} <= cols, str(sorted(cols)))
n = c.execute("SELECT COUNT(*) FROM persons").fetchone()[0]
ck("dữ liệu cũ còn nguyên", n == 1, str(n))
ck("_migrate_persons trả danh sách cột vừa thêm", len(added) >= 8, str(added))
again = repo._migrate_persons(c)
ck("chạy lần 2 vô hại (không ALTER lại)", again == [], str(again))
c.close()


# ═══════════════════════════════════════════════════════════ E. teach + commands
section("E. /teach đọc policy + /policy chỉ owner")
name, values = teach._parse_inline("Lan | cccd=012345678901 | dob=12/03/1990")
ck("parse câu dạy ra tên", name == "Lan", name)
ck("parse ra CCCD", values.get("cccd") == "012345678901", str(values))
ck("parse ra ngày sinh", values.get("dob") == "12/03/1990", str(values))
n2, v2 = teach._parse_inline("ten=Nam | sdt=0912345678")
ck("hiểu bí danh ten=/sdt=, lấy luôn ten làm tên gọi",
   n2 == "Nam" and v2.get("phone") == "0912345678", f"{n2} {v2}")

bot = FakeBot()
teach.register(bot)
ck("đăng ký handler /teach, /who, /policy",
   {"teach", "who", "policy"} <= set(bot.handlers), str(sorted(bot.handlers)))

# người lạ gõ /teach → bị chặn
bot.sent.clear()
bot.handlers["teach"](FakeMessage("/teach Lan | cccd=012345678901", uid=USER))
ck("/teach: người lạ bị chặn", t("vi", "toast.only_admin") in bot.last(), bot.last())
ck("/teach: người lạ không tạo hồ sơ", repo.person_get(USER, "Lan") is None)

# chủ bot gõ /teach, policy cho phép → hỏi trường kế tiếp
bot.sent.clear()
bot.handlers["teach"](FakeMessage("/teach Hoa | cccd=012345678901", uid=OWNER))
ck("/teach: chủ bot được đi tiếp", t("vi", "toast.only_admin") not in bot.last(), bot.last())
ck("/teach: đã vào luồng hỏi trường", repo.get_state(OWNER) is not None)

# trường bị deny thì KHÔNG lưu (đi qua _save lọc)
pol.set_policy("privacy.address", "deny")
teach._save(bot, OWNER, OWNER, "vi", "Hoa", {"cccd": "012345678901", "address": "12 Le Loi Q1"})
rec = repo.person_get(OWNER, "Hoa")
ck("_save: lưu trường được phép", rec and rec["cccd"] == "012345678901", str(rec))
ck("_save: KHÔNG lưu trường bị deny", rec and not rec["address"], str(rec and rec["address"]))
ck("_save: câu xác nhận có che CCCD", "*" in bot.last() and "012345678901" not in bot.last(), bot.last())

# trường bị deny khi đang hỏi từng trường → báo chặn, không nhận giá trị
repo.set_state(OWNER, "teach:field", {"name": "Hoa", "values": {}, "field": "address"})
bot.sent.clear()
teach.handle_state(bot, FakeMessage("12 Le Loi Q1", uid=OWNER), "vi", "teach:field",
                   {"name": "Hoa", "values": {}, "field": "address"})
ck("nhập địa chỉ khi bị deny → báo chặn",
   any(t("vi", "teach.blocked", field="Địa chỉ") in txt for _, txt in bot.sent),
   str([txt[:40] for _, txt in bot.sent]))
rec2 = repo.person_get(OWNER, "Hoa")
ck("nhập địa chỉ khi bị deny → không ghi vào DB", rec2 and not rec2["address"], str(rec2 and rec2["address"]))
pol.reset_policy("privacy.address")

# /policy: owner đổi được
bot.sent.clear()
bot.handlers["policy"](FakeMessage("/policy privacy.phone deny", uid=OWNER))
ck("/policy: owner đổi được", pol.pol("privacy.phone") == "deny", pol.pol("privacy.phone"))
ck("/policy: có xác nhận đã lưu", t("vi", "policy.saved", key="privacy.phone", value="deny") in bot.last(), bot.last())

# /policy: người lạ không đổi được
bot.sent.clear()
bot.handlers["policy"](FakeMessage("/policy privacy.phone allow", uid=USER))
ck("/policy: người lạ bị chặn", pol.pol("privacy.phone") == "deny", pol.pol("privacy.phone"))
ck("/policy: người lạ nhận câu từ chối", t("vi", "policy.owner_only") in bot.last(), bot.last())

# /policy: xem danh sách
bot.sent.clear()
bot.handlers["policy"](FakeMessage("/policy", uid=OWNER))
ck("/policy: xem được danh sách", t("vi", "policy.title") in bot.last(), bot.last()[:120])

# /policy: giá trị sai bị báo lỗi, DB không đổi
bot.sent.clear()
bot.handlers["policy"](FakeMessage("/policy privacy.dob abc", uid=OWNER))
ck("/policy: giá trị sai bị báo lỗi", t("vi", "policy.bad", error="") in bot.last()[:80], bot.last()[:120])
ck("/policy: giá trị sai không ghi DB", pol.pol("privacy.dob") == "allow")

# /policy escape: gõ sai cú pháp
bot.sent.clear()
bot.handlers["policy"](FakeMessage("/policy abc", uid=OWNER))
ck("/policy: thiếu value → in hướng dẫn", t("vi", "policy.usage") in bot.last(), bot.last()[:120])

total = PASS + FAIL
print("\n" + "=" * 68)
print(f"KẾT QUẢ: {PASS}/{total} pass" + (f" — {FAIL} FAIL" if FAIL else "  ✅ TẤT CẢ ĐỀU QUA"))
if FAILED:
    print("\nCác mục hỏng:")
    for n in FAILED:
        print("  •", n)
print("=" * 68)
sys.exit(1 if FAIL else 0)
