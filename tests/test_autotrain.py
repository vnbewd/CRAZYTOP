#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Test cho training/autotrain.py — không cần mạng, không cần GPU, không cần Telegram.

Chạy: python3 tests/test_autotrain.py
Mỗi test dựng 1 "project giả" trong thư mục tạm (AUTOTRAIN_ROOT) nên KHÔNG đụng
data/ hay .env thật của bạn.
"""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import argparse
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
AT = REPO / "training" / "autotrain.py"

PASS = 0
FAIL = 0
FAILED: list[str] = []


def ck(name: str, cond: bool, extra: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
    else:
        FAIL += 1
        FAILED.append(name)
        print(f"  ❌ {name}" + (f" — {extra}" if extra else ""))


def run(root: Path, *args: str, timeout: int = 180) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env["AUTOTRAIN_ROOT"] = str(root)
    env.pop("AUTOTRAIN_STATE", None)
    env.pop("AUTOTRAIN_DATASET", None)
    env.pop("AUTOTRAIN_DB", None)
    env.pop("AUTOTRAIN_ENV", None)
    return subprocess.run(
        [sys.executable, str(AT), *args],
        capture_output=True,
        text=True,
        env=env,
        timeout=timeout,
    )


GOOD = [
    ("Viết kịch bản video 60 giây về pha sút phạt của Ronaldo năm 2018 cho người xem Việt Nam.",
     "HOOK\nPhút 88, tỉ số hoà, và cú sút đó đi vào lịch sử.\n\nTHÂN\n1) LỜI: Ba bước chạy đà. | HÌNH: cận chân, slow-mo 0.5x | CHỮ: Ba bước\n"
     "2) LỜI: Bóng vọt lên rồi mới rơi xuống. | HÌNH: góc sau lưng thủ môn | CHỮ: Quỹ đạo lạ\n\nCTA\nBạn nghĩ thủ môn đoán sai ở đâu?"),
    ("Cho mình 3 hook cho video về màn trình diễn của thủ môn tối qua, kèm lý do chọn.",
     "1) 9 pha cứu thua — và 1 pha sai vị trí. — SỐ LIỆU — vì mở bằng số, không lời chào\n"
     "2) Đội thắng, nhưng chỉ số lại nói ngược lại. — MÂU THUẪN — vì tạo tò mò\n"
     "3) Tại sao thủ môn hay bị đánh giá thấp? — CÂU HỎI NGƯỢC — vì khơi tranh luận\n\nCHỐT: 1 vì người xem thấy con số ngay giây đầu."),
    ("Viết caption đăng video highlight này cho Facebook, TikTok và YouTube, kèm hashtag.",
     "[FB]\nPha bóng này đáng xem lại hai lần. Bạn thấy thủ môn sai ở đâu?\n#bongda #highlight #crazytop\n\n"
     "[TikTok]\n9 pha cứu thua trong một trận. Xem phút 88.\n#bongda #thumon #crazytop\n\n"
     "[YouTube]\nTóm tắt trận đấu: 3 điểm chính, 2 bàn thắng và 1 pha gây tranh cãi.\n- Diễn biến\n- Thống kê\n- Nhận định\n#bongda #crazytop"),
    ("Thống kê trận đấu giúp mình: đội A kiểm soát 62%, sút 15 lần, 6 lần trúng đích, 2 bàn.",
     "Tóm tắt bằng số: kiểm soát bóng 62%, 15 pha dứt điểm, 6 lần trúng đích và 2 bàn thắng. "
     "Hiệu suất chuyển hoá 13%, cao hơn mức trung bình của giải. Đội B chỉ có 5 pha dứt điểm nhưng 1 bàn."),
    ("Giải thích ngắn gọn cho người mới: pressing cao là gì và vì sao nó tốn sức?",
     "Pressing cao là việc cả đội dâng lên áp sát ngay phần sân đối phương để buộc đối thủ chuyền hỏng. "
     "Nó tốn sức vì cầu thủ phải chạy nhiều pha nước rút liên tiếp, mỗi pha 20-30 mét, và phải giữ cự ly đội hình. "
     "Một đội pressing cao trung bình chạy thêm 1,5 km mỗi trận so với đội phòng ngự thấp."),
]
BAD_BANNED = (
    "Viết kịch bản video 60 giây về trận đấu tối qua cho kênh của mình.",
    "Dưới đây là kịch bản bạn cần, mình viết theo đúng cấu trúc HOOK THÂN CTA và có số liệu cụ thể cho từng beat nhé.",
)
BAD_PLACEHOLDER = (
    "Viết caption cho video highlight trận này giúp mình.",
    "Mô tả video: [CẦN ĐIỀN] nội dung chính ở đây, sau đó thêm hashtag và CTA cho người xem bình luận.",
)
CORRECTED = (
    "Viết lại kịch bản cho phần mở đầu video giúp mình nhé.",
    "Mở đầu bằng câu hỏi tu từ về phong độ của đội bóng, sau đó dẫn vào số liệu 3 trận gần nhất để tạo bối cảnh.",
)
FOLLOW_UP = "sai rồi, làm lại đi"


def make_project() -> Path:
    root = Path(tempfile.mkdtemp(prefix="autotrain-test-"))
    (root / "core").mkdir()
    shutil.copy(REPO / "core" / "system_prompt.txt", root / "core" / "system_prompt.txt")
    (root / "training").mkdir()
    shutil.copy(REPO / "training" / "golden_set.jsonl", root / "training" / "golden_set.jsonl")
    (root / "data").mkdir()
    (root / ".env").write_text(
        "BOT_TOKEN=test-token-khong-that\nMODEL_SMALL=qwen2.5:3b\nMODEL_BIG=qwen2.5:7b\n",
        encoding="utf-8",
    )
    db = root / "data" / "bot.sqlite3"
    con = sqlite3.connect(db)
    con.execute(
        "CREATE TABLE messages (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id BIGINT, "
        "scope TEXT, role TEXT, content TEXT, ts TEXT DEFAULT (datetime('now')))"
    )
    rows: list[tuple[int, str, str]] = []
    for i, (u, a) in enumerate(GOOD):
        rows.append((1000 + i, "user", u))
        rows.append((1000 + i, "assistant", a))
    rows.append((2000, "user", BAD_BANNED[0]))
    rows.append((2000, "assistant", BAD_BANNED[1]))
    rows.append((2001, "user", BAD_PLACEHOLDER[0]))
    rows.append((2001, "assistant", BAD_PLACEHOLDER[1]))
    rows.append((2002, "user", CORRECTED[0]))
    rows.append((2002, "assistant", CORRECTED[1]))
    rows.append((2002, "user", FOLLOW_UP))
    rows.append((1000, "user", GOOD[0][0]))          # trùng câu hỏi → phải bị dedupe
    rows.append((1000, "assistant", GOOD[0][1]))
    for uid, role, content in rows:
        con.execute("INSERT INTO messages(user_id, scope, role, content) VALUES (?,?,?,?)",
                    (uid, "chat", role, content))
    con.commit()
    con.close()
    return root


def main() -> int:
    root = make_project()
    try:
        # ---------------------------------------------------------- 1. selftest
        p = run(root, "selftest")
        ck("selftest exit 0", p.returncode == 0, p.stdout[-300:] + p.stderr[-300:])
        ck("selftest in TẤT CẢ ĐỀU QUA", "TẤT CẢ ĐỀU QUA" in p.stdout, p.stdout[-200:])

        # ---------------------------------------------------------- 2. collect
        p = run(root, "collect", "--json")
        ck("collect exit 0", p.returncode == 0, p.stderr[-300:])
        raw = [json.loads(l) for l in (root / "training/dataset/raw_pairs.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
        ck("collect giữ 5 cặp tốt", len(raw) == 5, f"got {len(raw)}")
        ck("collect loại câu bị sửa lại", all("Viết lại kịch bản" not in r["user"] for r in raw))
        ck("collect loại mở bài rác", all("Dưới đây là" not in r["assistant"] for r in raw))
        ck("collect loại placeholder", all("[CẦN ĐIỀN]" not in r["assistant"] for r in raw))
        ck("collect dedupe câu trùng", sum(1 for r in raw if r["user"] == GOOD[0][0]) == 1)
        ck("collect gán task", any(r["task"] == "video_script" for r in raw))
        ck("collect gán lang", all(r["lang"] in ("vi", "en", "zh") for r in raw))

        # ---------------------------------------------------------- 3. build
        inbox = root / "training" / "inbox"
        inbox.mkdir(parents=True, exist_ok=True)
        (inbox / "bad.jsonl").write_text(
            json.dumps({"user": "Viết caption cho video này giúp mình nhé", "assistant": "Dưới đây là caption bạn cần, mình viết đủ dài và có hashtag nhé #bongda #hay"}, ensure_ascii=False) + "\n"
            + json.dumps({"user": "Tóm tắt bài này giúp mình", "assistant": "Mô tả: [CẦN ĐIỀN] nội dung chính và phần dùng được cho kênh của bạn"}, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        p = run(root, "build", "--min-samples", "300", "--json")
        ck("build exit 0", p.returncode == 0, p.stderr[-300:])
        train = [json.loads(l) for l in (root / "training/dataset/train.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
        val = [json.loads(l) for l in (root / "training/dataset/val.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
        ck("build có train+val", len(train) >= 1 and len(val) >= 1, f"{len(train)}/{len(val)}")
        rec = train[0]
        ck("build đúng 3 message", [m["role"] for m in rec["messages"]] == ["system", "user", "assistant"])
        ck("build system là Ring 0", "CRAZYTOP" in rec["messages"][0]["content"])
        ck("build system đã khoá ngôn ngữ", "Reply ONLY in" in rec["messages"][0]["content"])
        ck("build system không còn placeholder", "{LANG_NAME}" not in rec["messages"][0]["content"])
        ck("build không trùng prompt", len({r["messages"][1]["content"] for r in train}) == len(train))
        report = json.loads((root / "training/dataset/report.json").read_text(encoding="utf-8"))
        ck("build report có lý do loại", "drop:banned_opening" in report["rejects"])
        ck("build báo chưa đủ mẫu", report["ready_to_train"] is False)

        # ---------------------------------------------------------- 4. eval
        p = run(root, "eval", "--driver", "stub", "--json")
        d = json.loads(p.stdout)
        ck("eval stub tốt = 100", d["score"] == 100.0, str(d["score"]))
        ck("eval có baseline", d["baseline"] == 100.0)
        ck("eval đủ 19 mục", d["n"] == 19, str(d["n"]))
        p_bad = run(root, "eval", "--driver", "stub", "--stub-quality", "bad", "--json")
        db_ = json.loads(p_bad.stdout)
        ck("eval mẫu dở tụt điểm", db_["score"] < d["score"] - 20, str(db_["score"]))
        ck("eval báo delta âm", db_["delta"] is not None and db_["delta"] < 0)
        p_strict = run(root, "eval", "--driver", "stub", "--stub-quality", "bad", "--strict", "--threshold", "3")
        ck("eval --strict trả mã 4 khi tụt", p_strict.returncode == 4, str(p_strict.returncode))

        # ---------------------------------------------------------- 5. job
        p = run(root, "job")
        ck("job chặn khi < 300 mẫu", p.returncode == 3, str(p.returncode))
        p = run(root, "job", "--force", "--min-samples", "1", "--zip")
        ck("job --force tạo được", p.returncode == 0, p.stderr[-300:])
        jobs = sorted(d for d in (root / "training/jobs").iterdir() if d.is_dir())
        ck("job tạo 1 thư mục", len(jobs) == 1)
        job = jobs[0]
        for name in ("train.jsonl", "val.jsonl", "train_gpu.py", "Modelfile.lora", "manifest.json", "README.txt"):
            ck(f"job có {name}", (job / name).exists())
        man = json.loads((job / "manifest.json").read_text(encoding="utf-8"))
        import hashlib
        ck("manifest sha khớp train.jsonl",
           man["files"]["train.jsonl"] == hashlib.sha256((job / "train.jsonl").read_bytes()).hexdigest())
        ck("manifest có ring0 sha", len(man["ring0"]["sha256"]) == 64)
        ck("manifest ghi rõ hyper", man["hyper"]["epochs"] == 2.0 and man["hyper"]["rank"] == 16)
        ck("job có zip trong thư mục", (job / "job.zip").exists())
        ck("train_gpu có kiểm GPU", "cuda.is_available" in (job / "train_gpu.py").read_text(encoding="utf-8"))

        # ---------------------------------------------------------- 6. train (không GPU)
        p = run(root, "train")
        if shutil.which("nvidia-smi"):
            ck("train: có GPU nên không kiểm nhánh chặn", True)
        else:
            ck("train chặn khi không có GPU", p.returncode == 5, str(p.returncode))
            ck("train chỉ đúng chỗ chạy job", "train_gpu.py" in p.stdout)

        # ---------------------------------------------------------- 7. status + loop
        p = run(root, "status", "--json")
        st = json.loads(p.stdout)
        ck("status có samples", st["samples"]["train"] >= 1)
        ck("status thấy job treo", st["outstanding_job"] is not None)
        ck("status ghi gpu_here", "gpu_here" in st)
        p = run(root, "loop", "--json", "--min-samples", "1")
        lp = json.loads(p.stdout)
        ck("loop exit 0", p.returncode == 0, p.stderr[-300:])
        ck("loop có khoá job", lp["job"] in ("created", "pending_old", "not_enough", "wait_new_samples"))
        ck("loop đếm mẫu", lp["train_samples"] >= 1)

        # ---------------------------------------------------------- 8. promote an toàn
        p = run(root, "promote", "--gguf", str(root / "khong-co.gguf"))
        ck("promote chặn khi thiếu gguf", p.returncode == 2, str(p.returncode))
        fake = root / "out" / "gguf"
        fake.mkdir(parents=True)
        (fake / "model.gguf").write_bytes(b"GGUF-gia-de-test")
        before = (root / ".env").read_text(encoding="utf-8")
        p = run(root, "promote", "--gguf", str(fake / "model.gguf"), "--model", "crazytop-lora:3b")
        ck("promote mặc định chỉ in kế hoạch", p.returncode == 0 and "chưa đổi gì" in p.stdout, p.stdout[-200:])
        ck("promote dry-run không sửa .env", (root / ".env").read_text(encoding="utf-8") == before)
        ck("promote kế hoạch có rollback", "rollback" in p.stdout.lower())
        p_yes = run(root, "promote", "--gguf", str(fake / "model.gguf"), "--yes")
        if shutil.which("ollama") is None:
            ck("promote --yes chặn khi máy thiếu ollama", p_yes.returncode == 6, str(p_yes.returncode))
            ck("promote --yes không đụng .env khi chưa tạo model",
               (root / ".env").read_text(encoding="utf-8") == before)
        else:
            ck("promote --yes: có ollama nên bỏ qua nhánh chặn", True)

        # ------------------------------------------- 9. eval tự động sau mỗi lần train
        os.environ["AUTOTRAIN_ROOT"] = str(root)
        sys.path.insert(0, str(REPO / "training"))
        import importlib
        A = importlib.import_module("autotrain")   # đọc AUTOTRAIN_ROOT lúc import
        jobdir = job
        (jobdir / "out").mkdir(exist_ok=True)
        (jobdir / "out" / "model.gguf").write_bytes(b"GGUF-gia")

        class _H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def _j(self, obj):
                raw = json.dumps(obj).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                self.wfile.flush()

            def do_GET(self):
                self._j({"ok": True})

            def do_POST(self):
                n = int(self.headers.get("Content-Length", 0))
                self.rfile.read(n)
                self._j({"answer": "ok", "model": "crazytop-lora:3b", "skills": [], "trace": []})

        api = HTTPServer(("127.0.0.1", 0), _H)
        threading.Thread(target=api.serve_forever, daemon=True).start()
        ns = argparse.Namespace(
            model="crazytop-lora:3b", api=f"http://127.0.0.1:{api.server_address[1]}",
            token="x", timeout=10.0, health_timeout=3.0, threshold=3.0,
            notify=False, admin_id=0,
        )
        rec_dead = A.auto_eval_after_train(jobdir, argparse.Namespace(
            model="crazytop-lora:3b", api="http://127.0.0.1:9", token="x",
            timeout=2.0, health_timeout=0.5, threshold=3.0, notify=False, admin_id=0))
        ck("train xong: API chết thì eval bỏ qua, không crash", rec_dead["eval"] == "skipped",
           str(rec_dead.get("reason"))[:120])
        ck("train xong: vẫn tìm ra file gguf", rec_dead["gguf"].endswith("model.gguf"))
        rec_live = A.auto_eval_after_train(jobdir, ns)
        ck("train xong: tự chấm điểm khi API sống", rec_live["eval"] == "done", str(rec_live)[:140])
        ck("train xong: eval ghi điểm + số mẫu", rec_live["score"] >= 0 and rec_live["n"] == 19)
        stA = A.load_state()
        ck("train xong: state có last_eval", stA["last_eval"]["model"] == "crazytop-lora:3b")
        # baseline đã có từ mục eval (stub=100) ⇒ train-eval KHÔNG được ghi đè mốc cũ
        ck("train xong: giữ nguyên baseline cũ", stA["baseline_score"] == 100.0, str(stA["baseline_score"]))
        ck("train xong: có delta so baseline", rec_live["delta"] is not None)
        p_no = run(root, "train", "--no-eval", "--help")
        ck("train có cờ --no-eval", p_no.returncode == 0)

        # ---------------------------------------------------------- 9. golden set hợp lệ
        gold = [json.loads(l) for l in (root / "training/golden_set.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
        ck("golden đủ 3 ngôn ngữ", {g["lang"] for g in gold} == {"vi", "en", "zh"})
        ck("golden phủ >= 6 loại việc", len({g["task"] for g in gold}) >= 6)
        ck("golden id không trùng", len({g["id"] for g in gold}) == len(gold))
    finally:
        shutil.rmtree(root, ignore_errors=True)

    total = PASS + FAIL
    print("\n" + "=" * 68)
    print(f"KẾT QUẢ: {PASS}/{total} pass" + (f"  —  {FAIL} FAIL" if FAIL else "  ✅ TẤT CẢ ĐỀU QUA"))
    if FAILED:
        print("\nCác mục hỏng:")
        for name in FAILED:
            print("  •", name)
    print("=" * 68)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
