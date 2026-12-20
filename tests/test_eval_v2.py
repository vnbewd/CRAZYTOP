# -*- coding: utf-8 -*-
"""tests/test_eval_v2.py — test cho cổng eval v2 (giám khảo + cache + cổng pass/fail).

Chạy:
    python3 -m unittest discover -s tests -p 'test_eval_v2.py' -v

Không cần mạng: dựng một server giả OpenAI-compatible trên 127.0.0.1 (cổng tự chọn).
Không đụng data/ thật; mọi state nằm trong thư mục tạm.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TRAINING = ROOT / "training"
sys.path.insert(0, str(TRAINING))

_TMP_STATE = tempfile.mkdtemp(prefix="evalv2-test-")
os.environ["AUTOTRAIN_STATE"] = _TMP_STATE
os.environ["AUTOTRAIN_ENV"] = str(Path(_TMP_STATE) / "no.env")
os.environ["JUDGE_CACHE"] = str(Path(_TMP_STATE) / "judge_cache.sqlite3")

import autotrain  # noqa: E402
import eval_v2  # noqa: E402
import judge as J  # noqa: E402


# ------------------------------------------------------------------ server giả


class FakeHandler(BaseHTTPRequestHandler):
    calls: list = []
    mode: str = "ok"
    lock = threading.Lock()

    def log_message(self, *a):  # tắt log ồn
        return

    def _send(self, code: int, obj: dict):
        data = json.dumps(obj).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):  # noqa: N802
        n = int(self.headers.get("Content-Length", "0") or 0)
        body = json.loads(self.rfile.read(n).decode("utf-8") or "{}")
        with FakeHandler.lock:
            FakeHandler.calls.append(body)
            idx = len(FakeHandler.calls)

        if FakeHandler.mode == "500_once" and idx == 1:
            self._send(500, {"error": "boom"})
            return
        if FakeHandler.mode == "500_always":
            self._send(500, {"error": "boom"})
            return
        if FakeHandler.mode == "garbage":
            content = "xin chào, tôi không trả JSON"
        elif FakeHandler.mode == "bad":
            content = json.dumps(
                {"scores": {"relevance": 1, "quality": 1, "expertise": 0, "format": 1},
                 "verdict": "fail", "hard_fail": ["off_topic"], "issues": ["không bám đề"], "fix": "làm lại"}
            )
        else:
            content = json.dumps(
                {"scores": {"relevance": 5, "quality": 4, "expertise": 4, "format": 5},
                 "verdict": "pass", "hard_fail": [], "issues": [], "fix": ""}
            )
            content = "```json\n" + content + "\n```"
        self._send(
            200,
            {
                "choices": [{"message": {"role": "assistant", "content": content}}],
                "usage": {"prompt_tokens": 120, "completion_tokens": 40},
                "model": body.get("model", "fake"),
            },
        )


def start_fake_server():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), FakeHandler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv


def stop_fake_server(srv):
    srv.shutdown()
    srv.server_close()


def make_cfg(port: int, retries: int = 1, timeout: float = 5.0) -> J.JudgeConfig:
    return J.JudgeConfig(
        provider="test", model="fake-judge-1", url=f"http://127.0.0.1:{port}/v1/chat/completions",
        api_key="test-key", timeout=timeout, retries=retries, max_tokens=400, temperature=0.0,
    )


def sample_items(n: int = 2) -> list[dict]:
    return [
        {
            "id": f"t{i}",
            "lang": "vi",
            "task": "qa_summary",
            "prompt": f"Giải thích pressing cao cho người mới (đề {i})",
            "needs": ["pressing"],
            "forbid_openings": True,
            "min_words": 12,
        }
        for i in range(n)
    ]


class TmpStateCase(unittest.TestCase):
    def setUp(self):
        FakeHandler.calls = []
        FakeHandler.mode = "ok"
        p = Path(_TMP_STATE)
        for f in p.glob("*.json"):
            f.unlink()
        for f in p.glob("judge_cache*.sqlite3*"):
            f.unlink()
        cf = Path(os.environ["JUDGE_CACHE"])
        for f in cf.parent.glob(cf.name + "*"):
            try:
                f.unlink()
            except OSError:
                pass

    def tearDown(self):
        pass


# ------------------------------------------------------------------ test lẻ


class ParseTest(unittest.TestCase):
    def test_json_trong_fence(self):
        s = '```json\n{"scores":{"relevance":4,"quality":5,"expertise":3,"format":4}}\n```'
        p = J.parse_judge_json(s)
        self.assertIsNotNone(p)
        self.assertEqual(p["dims"]["quality"], 5.0)

    def test_json_lan_trong_chu(self):
        s = 'Kết quả chấm: {"scores":{"relevance":2,"quality":"3","expertise":1,"format":4},"hard_fail":["wrong_lang"]} hết.'
        p = J.parse_judge_json(s)
        self.assertIsNotNone(p)
        self.assertEqual(p["hard_fail"], ["wrong_lang"])
        self.assertLessEqual(J.score_from_dims(p["dims"], p["hard_fail"]), 35.0)

    def test_dang_phang_khong_co_scores(self):
        p = J.parse_judge_json('{"relevance":5,"quality":5,"expertise":5,"format":5}')
        self.assertIsNotNone(p)
        self.assertEqual(J.score_from_dims(p["dims"]), 100.0)

    def test_rac_thi_tra_none(self):
        self.assertIsNone(J.parse_judge_json("không phải json"))
        self.assertIsNone(J.parse_judge_json(""))
        self.assertIsNone(J.parse_judge_json('{"foo": 1}'))

    def test_kep_diem_va_lam_tron(self):
        d = {k: 99 for k in J.DIMENSIONS}
        self.assertEqual(J.score_from_dims(d), 100.0)
        d = {k: -3 for k in J.DIMENSIONS}
        self.assertEqual(J.score_from_dims(d), 0.0)

    def test_hard_fail_dat_tran(self):
        perf = {"relevance": 5, "quality": 5, "expertise": 5, "format": 5}
        self.assertEqual(J.score_from_dims(perf, []), 100.0)
        self.assertLessEqual(J.score_from_dims(perf, ["fabricated_numbers"]), 55.0)
        self.assertEqual(J.score_from_dims(perf, ["empty"]), 0.0)


class PromptTest(unittest.TestCase):
    def test_co_du_de_bai_va_cau_tra_loi(self):
        msgs = J.build_judge_messages("Đề ABC", "Trả lời XYZ", "video_script", "vi", ["HOOK"])
        self.assertEqual(msgs[0]["role"], "system")
        u = msgs[1]["content"]
        self.assertIn("Đề ABC", u)
        self.assertIn("Trả lời XYZ", u)
        self.assertIn("HOOK", u)
        self.assertIn("JSON", msgs[0]["content"])

    def test_task_la_chon_rubric_mac_dinh(self):
        u = J.build_judge_messages("p", "a", "task_khong_ton_tai")[1]["content"]
        self.assertIn(J.DEFAULT_RUBRIC, u)


# ------------------------------------------------------------------ chạy thật với server giả


class JudgeWithServerTest(TmpStateCase):
    def setUp(self):
        super().setUp()
        self.srv = start_fake_server()
        self.port = self.srv.server_address[1]

    def tearDown(self):
        stop_fake_server(self.srv)

    def _judge(self, retries=1):
        cache = J.JudgeCache(Path(os.environ["JUDGE_CACHE"]))
        return J.Judge(config=make_cfg(self.port, retries=retries), cache=cache)

    def test_goi_giám_khao_va_cache_lan_hai(self):
        j = self._judge()
        it = sample_items(1)[0]
        r1 = j.grade(it, "Pressing cao là dồn ép sớm để đoạt bóng ở phần sân đối phương.")
        self.assertIsNotNone(r1["score"])
        self.assertFalse(r1["cached"])
        self.assertEqual(len(FakeHandler.calls), 1)
        self.assertEqual(r1["tokens_in"], 120)
        self.assertEqual(r1["tokens_out"], 40)
        j2 = self._judge()
        r2 = j2.grade(it, "Pressing cao là dồn ép sớm để đoạt bóng ở phần sân đối phương.")
        self.assertTrue(r2["cached"])
        self.assertEqual(len(FakeHandler.calls), 1, "cache phải chặn lần gọi thứ hai")
        self.assertEqual(j2.calls, 0)
        self.assertEqual(r2["score"], r1["score"])

    def test_cache_khac_khi_cau_tra_loi_khac(self):
        j = self._judge()
        it = sample_items(1)[0]
        j.grade(it, "câu một")
        j.grade(it, "câu hai")
        self.assertEqual(len(FakeHandler.calls), 2)

    def test_retry_500_roi_ok(self):
        FakeHandler.mode = "500_once"
        j = self._judge(retries=1)
        r = j.grade(sample_items(1)[0], "một câu trả lời đủ dài để chấm")
        self.assertIsNotNone(r["score"])
        self.assertEqual(len(FakeHandler.calls), 2)

    def test_500_lien_tuc_tra_loi_va_khong_giau_loi(self):
        FakeHandler.mode = "500_always"
        j = self._judge(retries=1)
        r = j.grade(sample_items(1)[0], "một câu trả lời")
        self.assertIsNone(r["score"])
        self.assertIn("error", r)
        self.assertEqual(j.errors, 1)
        st = J.JudgeCache(Path(os.environ["JUDGE_CACHE"])).stats()
        self.assertEqual(st["n"], 0, "lỗi thì không được ghi vào cache")

    def test_json_rac_thi_thu_lai_roi_loi(self):
        FakeHandler.mode = "garbage"
        j = self._judge(retries=0)
        r = j.grade(sample_items(1)[0], "một câu trả lời")
        self.assertIsNone(r["score"])
        self.assertIn("error", r)

    def test_max_calls_chan_goi_them(self):
        cache = J.JudgeCache(Path(os.environ["JUDGE_CACHE"]))
        j = J.Judge(config=make_cfg(self.port), cache=cache, max_calls=1)
        items = sample_items(3)
        rs = [j.grade(it, f"trả lời riêng cho đề {it['id']}") for it in items]
        self.assertEqual(len(FakeHandler.calls), 1)
        self.assertIsNotNone(rs[0]["score"])
        self.assertEqual(rs[1].get("error"), "max_calls")
        self.assertIsNone(rs[2]["score"])


# ------------------------------------------------------------------ evaluate() + cổng


class EvaluateFlowTest(TmpStateCase):
    def setUp(self):
        super().setUp()
        self.srv = start_fake_server()
        self.port = self.srv.server_address[1]

    def tearDown(self):
        stop_fake_server(self.srv)

    def _run(self, quality: str, mode: str = "ok", min_score: float = 70.0):
        FakeHandler.mode = mode
        cache = J.JudgeCache(Path(os.environ["JUDGE_CACHE"]))
        j = J.Judge(config=make_cfg(self.port), cache=cache)
        return eval_v2.evaluate(
            sample_items(3), driver="stub", model=None, api="", token="", timeout=5,
            stub_quality=quality, judge_obj=j, workers=1, min_score=min_score, progress=False,
        )

    def test_gop_diem_dung_cong_thuc(self):
        res = self._run("good")
        for it in res["items"]:
            expect = round(0.4 * it["rule_score"] + 0.6 * it["judge_score"], 1)
            self.assertAlmostEqual(it["final_score"], expect, places=1)
        self.assertEqual(res["n"], 3)
        self.assertAlmostEqual(res["score"], round(sum(i["final_score"] for i in res["items"]) / 3, 1))
        self.assertIn("by_task", res)
        self.assertIn("by_lang", res)
        self.assertEqual(res["judge"]["model"], "fake-judge-1")

    def test_cau_tra_loi_tot_dat_cong_cau_rac_truot(self):
        good = self._run("good")
        self.assertEqual(good["pass_rate"], 100.0)
        bad = self._run("bad", mode="bad")
        self.assertEqual(bad["pass_rate"], 0.0)
        self.assertLess(bad["score"], 45)
        self.assertGreater(good["score"], bad["score"])
        self.assertIn("off_topic", bad["hard_fail"])

    def test_khong_co_giam_khao_thi_quay_ve_luat_cu(self):
        res = eval_v2.evaluate(
            sample_items(2), driver="stub", model=None, api="", token="", timeout=5,
            stub_quality="good", judge_obj=None, workers=1, progress=False,
        )
        self.assertIsNone(res["judge_score"])
        self.assertEqual(res["judge_missing"], 0)
        for it in res["items"]:
            self.assertEqual(it["final_score"], it["rule_score"])
            self.assertEqual(it["judge_status"], "skipped")

    def test_giam_khao_loi_thi_truot_khong_am_tham_cho_qua(self):
        res = self._run("good", mode="500_always")
        self.assertEqual(res["judge_missing"], 3)
        self.assertTrue(all(i["judge_status"] == "error" for i in res["items"]))
        # điểm gộp lúc này chỉ còn luật cũ → vẫn tính, nhưng judge_missing báo rõ
        self.assertIsNone(res["judge_score"])


# ------------------------------------------------------------------ CLI


class CliTest(unittest.TestCase):
    def setUp(self):
        self.state = tempfile.mkdtemp(prefix="evalv2-cli-")
        p = Path(self.state)
        for f in p.glob("*.json"):
            f.unlink()

    def _env(self):
        e = dict(os.environ)
        e["AUTOTRAIN_STATE"] = self.state
        e["JUDGE_CACHE"] = str(Path(self.state) / "cache.sqlite3")
        e["AUTOTRAIN_ENV"] = str(Path(self.state) / "no.env")
        return e

    def _run(self, *args):
        return subprocess.run(
            [sys.executable, str(TRAINING / "eval_v2.py"), *args],
            cwd=str(ROOT), env=self._env(), capture_output=True, text=True, timeout=120,
        )

    def test_run_stub_fake_judge_va_report(self):
        r = self._run("run", "--driver", "stub", "--fake-judge", "--limit", "4", "--quiet")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertIn("EVAL v2", r.stdout)
        latest = Path(self.state) / "eval-v2-latest.json"
        self.assertTrue(latest.exists())
        data = json.loads(latest.read_text(encoding="utf-8"))
        self.assertEqual(data["n"], 4)
        self.assertEqual(data["judge"]["provider"], "fake")
        self.assertTrue((Path(self.state) / "state.json").exists())

        rep = self._run("report")
        self.assertEqual(rep.returncode, 0, rep.stderr)
        self.assertIn("Báo cáo eval v2", rep.stdout)
        self.assertIn("Loại việc", rep.stdout)

    def test_strict_tut_thi_exit_4(self):
        # chốt baseline thấp giả, rồi chạy bản bad → phải trượt cổng
        st = Path(self.state) / "state.json"
        st.write_text(json.dumps({"baseline_v2_score": 99.0, "history": []}), encoding="utf-8")
        r = self._run("run", "--driver", "stub", "--fake-judge", "--stub-quality", "bad",
                      "--limit", "2", "--strict", "--threshold", "3", "--quiet")
        self.assertEqual(r.returncode, 4, r.stdout + r.stderr)
        self.assertIn("TRƯỢT CỔNG", r.stdout)

    def test_set_baseline_ghi_vao_state(self):
        r = self._run("run", "--driver", "stub", "--fake-judge", "--limit", "2",
                      "--set-baseline", "--quiet")
        self.assertEqual(r.returncode, 0, r.stderr)
        st = json.loads((Path(self.state) / "state.json").read_text(encoding="utf-8"))
        self.assertIsNotNone(st.get("baseline_v2_score"))
        self.assertIn("last_eval_v2", st)

    def test_regrade_dung_lai_cau_tra_loi_cu(self):
        self.assertEqual(self._run("run", "--driver", "stub", "--fake-judge", "--limit", "2", "--quiet").returncode, 0)
        latest = Path(self.state) / "eval-v2-latest.json"
        before = json.loads(latest.read_text(encoding="utf-8"))
        r = self._run("regrade", "--fake-judge")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        after = json.loads(latest.read_text(encoding="utf-8"))
        self.assertEqual(after["n"], before["n"])
        self.assertEqual([x["answer"] for x in after["items"]], [x["answer"] for x in before["items"]])

    def test_selftest_cli(self):
        r = self._run("selftest")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("SELFTEST OK", r.stdout)

    def test_cache_cli(self):
        r = self._run("cache", "stats")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('"n"', r.stdout)


if __name__ == "__main__":
    unittest.main(verbosity=2)
