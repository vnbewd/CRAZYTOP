# -*- coding: utf-8 -*-
"""tests/test_logv2.py — test cho schema log v2 + export/clean + bộ đề golden.

Chạy:
    python3 -m unittest discover -s tests -p 'test_logv2.py' -v

Chỉ dùng thư viện chuẩn, không cần mạng, không cần Telegram, không cần GPU.
Mỗi test tạo DB riêng trong thư mục tạm — không đụng data/ thật của bot.
"""
from __future__ import annotations

import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core import turnlog  # noqa: E402


def load_tool(name: str):
    path = ROOT / "tools" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"tool_{name}", path)
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


class RedactTest(unittest.TestCase):
    def test_che_pii(self):
        raw = ("SĐT 0912345678, CCCD 012345678901, mail a.b@example.com, "
               "token=abc123secret và mật khẩu: hunter2")
        out, hits = turnlog.redact(raw)
        for leak in ("0912345678", "012345678901", "a.b@example.com", "abc123secret", "hunter2"):
            self.assertNotIn(leak, out)
        self.assertGreaterEqual(hits, 4)

    def test_khong_che_so_lieu_bong_da(self):
        raw = "Kiểm soát 62%, thắng 2-1, chạy 11.2 km, xG 1.87, 90 phút."
        out, hits = turnlog.redact(raw)
        self.assertEqual(hits, 0, out)
        self.assertIn("62%", out)
        self.assertIn("2-1", out)


class LogTurnTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "data" / "turnlog.sqlite3"

    def tearDown(self):
        self.tmp.cleanup()

    def add(self, **kw):
        base = dict(
            user_text="Viết kịch bản 60 giây về pha sút phạt của Ronaldo năm 2018.",
            answer=("HOOK: Phút 88, tỉ số 1-1.\nTHÂN:\n1) LỜI: Cú sút đi qua hàng rào.\n"
                    "HÌNH: slow-mo 0.5x góc sau khung thành.\nCTA: Bạn nghĩ hàng rào đứng sai chỗ nào?"),
            lang="vi", provider="local", model="qwen2.5:3b", skills=["video_script"],
            tool_trace=[{"name": "fetch_url", "ok": True}], user_id=12345,
            session_id="s1", db_path=self.db, jsonl=False,
        )
        base.update(kw)
        return turnlog.log_turn(**base)

    def test_ghi_va_khong_luu_user_id(self):
        res = self.add()
        self.assertTrue(res["ok"], res)
        st = turnlog.stats(self.db)
        self.assertEqual(st["total"], 1)
        self.assertEqual(st["by_lang"], {"vi": 1})
        with turnlog._db(self.db) as con:  # noqa: SLF001
            row = dict(con.execute("SELECT * FROM turns").fetchone())
        self.assertNotIn("12345", json.dumps(row, ensure_ascii=False))
        self.assertEqual(len(row["chat_hash"]), 16)
        self.assertEqual(row["route"], "local")
        self.assertTrue(row["ring0_sha"] or row["ring0_sha"] == "")  # không bắt buộc có file prompt
        self.assertEqual(row["task"], "video_script")

    def test_tin_hieu_luot_sau(self):
        first = self.add()
        res = turnlog.close_open_turns(session_id="s1", next_user_text="sai rồi, viết lại đi", db_path=self.db)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["closed"], 1)
        with turnlog._db(self.db) as con:  # noqa: SLF001
            row = dict(con.execute("SELECT * FROM turns WHERE turn_id=?", (first["turn_id"],)).fetchone())
        self.assertEqual(row["status"], "closed")
        signals = json.loads(row["signals"])
        self.assertTrue(signals.get("corrected"))
        self.assertEqual(row["drop_reason"], "user_corrected")

    def test_hoi_lai_bi_coi_la_reask(self):
        self.add()
        turnlog.close_open_turns(
            session_id="s1",
            next_user_text="Viết kịch bản 60 giây về pha sút phạt của Ronaldo năm 2018",
            db_path=self.db,
        )
        with turnlog._db(self.db) as con:  # noqa: SLF001
            row = dict(con.execute("SELECT * FROM turns").fetchone())
        self.assertTrue(json.loads(row["signals"]).get("reask"))

    def test_mot_luot_khong_nem_loi(self):
        res = turnlog.log_turn(user_text="", answer="", db_path=self.db, jsonl=False)
        self.assertTrue(res["ok"], res)
        res2 = turnlog.log_turn(
            user_text="x", answer="y", db_path=Path(self.tmp.name) / "khong/ghi/duoc/t.db", jsonl=False
        )
        self.assertIn("ok", res2)


class ExportCleanTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "data").mkdir(parents=True, exist_ok=True)
        (self.root / "training").mkdir(parents=True, exist_ok=True)
        self.db = self.root / "data" / "turnlog.sqlite3"
        self.export_clean = load_tool("export_clean")

    def tearDown(self):
        self.tmp.cleanup()

    def add(self, user, answer, lang="vi", signals=None, uid=1, quality=None):
        res = turnlog.log_turn(
            user_text=user, answer=answer, lang=lang, provider="local", model="m",
            user_id=uid, session_id=f"s{uid}", db_path=self.db, jsonl=False,
        )
        if signals:
            turnlog.set_signal(res["turn_id"], **signals)
        if quality is not None:
            with turnlog._db(self.db) as con:  # noqa: SLF001
                con.execute("UPDATE turns SET quality=? WHERE turn_id=?", (quality, res["turn_id"]))
                con.commit()
        turnlog.close_turn(res["turn_id"], db_path=self.db)
        return res

    def test_export_roi_clean(self):
        good = ("HOOK: Kiểm soát 62% mà vẫn thua.\nTHÂN: 1) LỜI: Sút 15 lần, 6 trúng đích.\n"
                "HÌNH: đồ hoạ hai cột.\nCTA: Bạn nghĩ đội nào sai ở đây?")
        self.add("Viết kịch bản 60 giây về trận thua này giúp mình.", good)
        self.add("Viết kịch bản 60 giây về trận thua này giúp mình.", good, uid=2)  # trùng câu hỏi
        self.add("sai rồi", "Dạ vâng, mình xin lỗi vì câu trả lời chưa đúng, để mình làm lại.", uid=3)
        self.add("Chào bạn", "Chắc chắn rồi! " + "Nội dung lan man " * 20, uid=4)

        ns = type("NS", (), {"root": str(self.root), "since": "", "batch": "", "min_quality": 0.0,
                             "limit": 0, "re_export": False, "no_mark": False, "dry_run": False})()
        rc = self.export_clean.cmd_export(ns)
        self.assertEqual(rc, 0)
        raw = self.root / "training" / "dataset" / "raw_pairs.raw.jsonl"
        self.assertTrue(raw.exists())
        self.assertEqual(len(raw.read_text(encoding="utf-8").strip().splitlines()), 4)

        ns2 = type("NS", (), {"root": str(self.root), "input": [], "with_v1": "", "no_db": False,
                              "db_limit": 0, "min_user": 8, "min_reply": 60, "max_reply": 9000,
                              "min_quality": 0.5, "keep_corrected": False, "no_balance": False,
                              "max_share": 0.8})()
        rc = self.export_clean.cmd_clean(ns2)
        self.assertEqual(rc, 0)
        kept = [json.loads(x) for x in (self.root / "training" / "dataset" / "raw_pairs.jsonl")
                .read_text(encoding="utf-8").strip().splitlines()]
        self.assertEqual(len(kept), 1, kept)
        for key in ("user", "assistant", "lang", "task", "src"):
            self.assertIn(key, kept[0])
        report = json.loads((self.root / "training" / "dataset" / "report.clean.json").read_text(encoding="utf-8"))
        self.assertIn("near_dup_prompt", report["dropped"])
        self.assertIn("banned_opening", "".join(report["dropped"]))
        sft = (self.root / "training" / "sft_clean.jsonl").read_text(encoding="utf-8").strip().splitlines()
        self.assertEqual(len(sft), 1)
        self.assertEqual(json.loads(sft[0])["messages"][1]["role"], "assistant")


class GoldenTest(unittest.TestCase):
    def test_bo_de_hop_le(self):
        gen = load_tool("gen_golden")
        items = gen.build()
        self.assertEqual(len(items), 200)
        res = gen.validate(items)
        self.assertTrue(res["ok"], res["problems"][:10])
        for task in gen.TASK_ORDER:
            self.assertTrue(any(x["task"] == task for x in items), task)
        langs = {x["lang"] for x in items}
        self.assertTrue({"vi", "en", "zh"} <= langs)
        # mọi đề phải có id duy nhất + prompt không rỗng
        ids = [x["id"] for x in items]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertTrue(all(x["prompt"].strip() for x in items))


if __name__ == "__main__":
    unittest.main(verbosity=2)
