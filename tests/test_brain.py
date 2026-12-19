# -*- coding: utf-8 -*-
"""Test cho lớp Brain + Telemetry. Chạy: python3 tests/test_brain.py

Phạm vi: CHỈ test phần mình viết (parse tool, lọc stream, che dữ liệu, chấm điểm,
khử trùng, cắt context). KHÔNG import app/server.py, KHÔNG gọi mạng, KHÔNG cần
API key — nên chạy được ở mọi máy, kể cả khi chưa cài gì.

Vì sao tách khỏi tests/test_all.py của repo: file đó cần Ollama + thư viện đã cài.
File này phải chạy được trong 1 giây để còn dám chạy trước mỗi lần sửa code.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.brain import (  # noqa: E402
    TOOL_TAG,
    ToolStreamFilter,
    _fit_messages,
    _normalise_messages,
    build_tool_protocol,
    extract_tool_calls,
)
from app import telemetry  # noqa: E402

PASS = 0
FAIL = 0
FAILS: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  ok   {name}")
    else:
        FAIL += 1
        FAILS.append(f"{name} — {detail}")
        print(f"  FAIL {name}  {detail}")


# ============================================================ 1. parse tool

def test_extract() -> None:
    print("\n[1] extract_tool_calls")

    t = 'Mình xem giúp bạn.\n[TOOL: fetch_url {"url": "https://a.com/x"}]\n'
    clean, calls = extract_tool_calls(t)
    check("1 thẻ cơ bản", len(calls) == 1 and calls[0]["function"]["name"] == "fetch_url")
    check("tham số đúng", calls[0]["function"]["arguments"].get("url") == "https://a.com/x")
    check("chữ còn lại sạch", clean == "Mình xem giúp bạn.")

    t = '[TOOL: fetch_url {"url":"https://a.com"}]'
    clean, calls = extract_tool_calls(t)
    check("không có chữ thừa", clean == "" and len(calls) == 1)

    t = "[TOOL: note_save]"
    clean, calls = extract_tool_calls(t)
    check("tool không tham số", len(calls) == 1 and calls[0]["function"]["arguments"] == {})

    t = '[TOOL: note_save {"text": "a]b", "tags": "x"}]'
    clean, calls = extract_tool_calls(t)
    check("dấu ] trong chuỗi", len(calls) == 1 and calls[0]["function"]["arguments"]["text"] == "a]b")

    t = '[TOOL: note_save {"text": "có \\" ngoặc kép \\" bên trong"}]'
    clean, calls = extract_tool_calls(t)
    check("escape trong chuỗi", len(calls) == 1 and 'ngoặc kép' in calls[0]["function"]["arguments"]["text"])

    t = '[TOOL: note_save {"text": "a"}]\n[TOOL: fetch_url {"url": "https://b"}]'
    clean, calls = extract_tool_calls(t)
    check("2 thẻ liên tiếp", len(calls) == 2)

    t = 'Giá vàng hôm nay [theo báo] là 90 triệu. [TOOL: fetch_url {"url": "x"}]'
    clean, calls = extract_tool_calls(t)
    check("ngoặc vuông thường không bị ăn", "[theo báo]" in clean and len(calls) == 1)

    t = "Không có thẻ nào ở đây."
    clean, calls = extract_tool_calls(t)
    check("không thẻ → nguyên văn", clean == t and calls == [])

    t = '[TOOL: note_save {"text": "thiếu ngoặc"]'
    clean, calls = extract_tool_calls(t)
    check("JSON hỏng không ném lỗi", isinstance(clean, str) and len(calls) == 1)

    t = '[TOOL: ]'
    clean, calls = extract_tool_calls(t)
    check("tên rỗng bỏ qua", calls == [])

    t = "[TOOL: fetch_url {,}]"
    clean, calls = extract_tool_calls(t)
    check("JSON dấu phẩy thừa", len(calls) == 1 and calls[0]["function"]["arguments"] == {})

    t = 'Xin chào [TOOL: run_shell {"cmd": "ls -la"}] tạm biệt'
    clean, calls = extract_tool_calls(t)
    check("chữ trước và sau thẻ", clean.strip() == "Xin chào  tạm biệt".replace("  ", " ") or "Xin chào" in clean)


# ============================================================ 2. lọc stream

def test_stream_filter() -> None:
    print("\n[2] ToolStreamFilter")

    f = ToolStreamFilter()
    out = f.feed("Xin chào") + f.feed(" bạn")
    check("không thẻ → nhả hết", out == "Xin chào bạn")

    f = ToolStreamFilter()
    pieces = ["Mình", " xem", "[TO", "OL: fetch_", 'url {"url": "x"}]', ""]
    out = "".join(f.feed(p) for p in pieces)
    check("thẻ bị cắt vụn → không lọt rác", out == "Mình xem", repr(out))
    check("đã đánh dấu dropped", f.dropped is True)

    f = ToolStreamFilter()
    out = f.feed("Giá [") + f.feed("theo báo]")
    check("dấu [ thường không bị giữ", out == "Giá [theo báo]")

    f = ToolStreamFilter()
    out = "".join(f.feed(c) for c in "abc[TOOL: note_save]def")
    check("ký tự từng cái", out == "abcdef", repr(out))

    f = ToolStreamFilter()
    f.feed("[TOOL: note_save")   # không có ]
    check("kẹt ngoặc → flush nhả lại", f.flush() == "[TOOL: note_save")

    f = ToolStreamFilter()
    out = f.feed("[") + f.feed("TO") + f.feed("OL: x]") + f.feed("sau")
    check("bỏ thẻ rồi vẫn nhả tiếp", out == "sau", repr(out))

    f = ToolStreamFilter()
    out = f.feed("100% [đúng]")
    check("ngoặc trong câu thường", out == "100% [đúng]", repr(out))


# ============================================================ 3. che dữ liệu

def test_redact() -> None:
    print("\n[3] redact")

    cases = [
        ("key là sk-abcdefghijklmnopqrstuvwx nhé", "sk-abcdefghijklmnopqrstuvwx"),
        ("gsk_ABCDEFGHIJKLMNOPQRSTUV", "gsk_ABCDEFGHIJKLMNOPQRSTUV"),
        ("csk-1234567890abcdefghij", "csk-1234567890abcdefghij"),
        ("AIzaSyD-1234567890abcdefghijklmnopq", "AIzaSyD-1234567890abcdefghijklmnopq"),
        ("token bot 123456789:AAHdqTcvCH1vGWJxfSeofSAs0K5PALDsaw", "123456789:AAHdqTcvCH1vGWJxfSeofSAs0K5PALDsaw"),
        ("mail: nguyen.van.a@example.com.vn", "nguyen.van.a@example.com.vn"),
        ("sđt 0912345678 gọi nhé", "0912345678"),
        ("sđt +84912345678", "+84912345678"),
        ("CCCD 012345678901", "012345678901"),
        ("thẻ 4111 1111 1111 1111", "4111 1111 1111 1111"),
        ("password=SuperSecret123", "SuperSecret123"),
        ("api_key: abcdef123456", "abcdef123456"),
        ("Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.abcdefghijklmnop", "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.abcdefghijklmnop"),
    ]
    for raw, secret in cases:
        out = telemetry.redact(raw)
        check(f"che: {raw[:28]}", secret not in out, f"lọt: {out}")

    keep = "Hôm nay trời đẹp, mình đi chơi lúc 15 giờ."
    check("không che nhầm câu thường", telemetry.redact(keep) == keep)

    keep2 = "Giá 1.234.567 đồng, tỉ số 2-1, ngày 15/12/2026"
    check("không che số liệu thường", telemetry.redact(keep2) == keep2)

    check("rỗng không ném", telemetry.redact("") == "")


# ============================================================ 4. chấm điểm

def test_quality() -> None:
    print("\n[4] quality_of")

    good = (
        "Theo thống kê mùa này, cầu thủ đó có 12 bàn sau 15 trận, hiệu suất 0,8 bàn/trận. "
        "Con số này cao hơn mùa trước 20%."
    )
    s, r = telemetry.quality_of("thống kê cầu thủ", good, lang="vi")
    check("câu tốt điểm cao", s >= 0.9, f"{s} {r}")

    s, r = telemetry.quality_of("x", "ngắn", lang="vi")
    check("quá ngắn bị trừ", s < 0.6, f"{s}")

    s, r = telemetry.quality_of(
        "x", "Chắc chắn rồi, đây là câu trả lời đầy đủ cho bạn về vấn đề này nhé bạn ơi.", lang="vi"
    )
    check("mở bài xấu bị trừ", any("mở bài" in x for x in r), f"{r}")

    s, r = telemetry.quality_of(
        "x", "This is a complete English answer that is long enough to pass the length check.", lang="vi"
    )
    check("sai ngôn ngữ bị trừ", s < 0.85, f"{s}")

    s, r = telemetry.quality_of(
        "x", "Mình đã kiểm tra link đó và thấy nội dung rất ổn, bạn yên tâm nhé.", lang="vi", tool_trace=[]
    )
    check("nhận đã dùng tool mà không có", any("tool" in x for x in r), f"{r}")

    s, r = telemetry.quality_of(
        "x",
        "Mình đã kiểm tra link đó và thấy nội dung rất ổn, bạn yên tâm nhé.",
        lang="vi",
        tool_trace=[{"name": "fetch_url", "ok": True}],
    )
    check("có tool thật thì không trừ điểm đó", not any("nhận đã dùng" in x for x in r), f"{r}")

    s, r = telemetry.quality_of("x", "", lang="vi", provider="groq")
    check("cloud trả rỗng = 0", s == 0.0, f"{s}")


# ============================================================ 5. khử trùng

def test_dedup() -> None:
    print("\n[5] Deduper / simhash")

    a = "Hôm nay đội tuyển Việt Nam thắng 2-1 trước Thái Lan ở phút 89."
    b = "Hôm nay đội tuyển Việt Nam thắng 2-1 trước Thái Lan ở phút 89."
    c = "Giá vàng trong nước tăng mạnh lên 90 triệu đồng mỗi lượng chiều nay."

    d = telemetry.Deduper()
    check("mẫu đầu tiên được nhận", d.add(a) is True)
    check("mẫu y hệt bị loại", d.add(b) is False)
    check("mẫu khác chủ đề được nhận", d.add(c) is True)

    d2 = telemetry.Deduper()
    long_a = "Đội tuyển Việt Nam đã có chiến thắng 2-1 trước Thái Lan trong trận chung kết tối qua."
    long_b = "Đội tuyển Việt Nam đã có chiến thắng 2-1 trước Thái Lan trong trận chung kết tối qua!"
    d2.add(long_a)
    check("khác 1 dấu câu vẫn bị coi là trùng", d2.add(long_b) is False)

    check("simhash 64 bit", 0 <= telemetry.simhash64(a) < (1 << 64))
    check("hamming cùng chuỗi = 0", telemetry.hamming(telemetry.simhash64(a), telemetry.simhash64(a)) == 0)


# ============================================================ 6. context

def test_context() -> None:
    print("\n[6] _fit_messages / _normalise_messages")

    msgs = [{"role": "system", "content": "S" * 100}]
    for i in range(30):
        msgs.append({"role": "user", "content": f"câu {i} " + "x" * 200})
        msgs.append({"role": "assistant", "content": f"đáp {i} " + "y" * 200})

    out = _fit_messages(msgs, max_context=4000)
    check("giữ system", out[0]["role"] == "system")
    check("cắt bớt lịch sử", len(out) < len(msgs), f"{len(out)}/{len(msgs)}")
    check("giữ câu cuối", out[-1]["content"].startswith("đáp 29"), out[-1]["content"][:20])

    tiny = _fit_messages(msgs, max_context=300)
    check("context nhỏ vẫn còn câu cuối", tiny[-1]["content"].startswith("đáp 29"))

    check(
        "không bắt đầu bằng role=tool",
        _fit_messages(
            [{"role": "system", "content": "s"}, {"role": "tool", "name": "x", "content": "r"}] * 3,
            max_context=200,
        )[0]["role"]
        == "system",
    )

    norm = _normalise_messages(
        [
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "hỏi"},
            {"role": "assistant", "content": "gọi tool", "tool_calls": [{"x": 1}]},
            {"role": "tool", "name": "fetch_url", "content": '{"ok": true}'},
        ]
    )
    check("tool → user có nhãn", norm[3]["role"] == "user" and "KẾT QUẢ CÔNG CỤ" in norm[3]["content"])
    check("bỏ tool_calls", "tool_calls" not in norm[1])

    merged = _normalise_messages(
        [{"role": "user", "content": "a"}, {"role": "user", "content": "b"}]
    )
    check("gộp 2 user liền nhau", len(merged) == 1 and "a" in merged[0]["content"] and "b" in merged[0]["content"])

    check("content None không ném", _normalise_messages([{"role": "user"}])[0]["content"] == "")


# ============================================================ 7. protocol

def test_protocol() -> None:
    print("\n[7] build_tool_protocol")

    specs = [
        {"type": "function", "function": {"name": "fetch_url", "description": "Đọc trang web", "parameters": {"properties": {"url": {}, "mode": {}}}}},
        {"type": "function", "function": {"name": "note_save", "description": "Lưu ghi chú", "parameters": {"properties": {"text": {}}}}},
    ]
    p = build_tool_protocol(specs)
    check("có mẫu thẻ", TOOL_TAG in p)
    check("liệt kê fetch_url", "fetch_url" in p)
    check("liệt kê tham số", "url" in p and "mode" in p)
    check("có luật 1 tool/lượt", "1 công cụ" in p or "1 công cụ mỗi lượt" in p)
    check("rỗng → chuỗi rỗng", build_tool_protocol(None) == "")
    check("danh sách rỗng → rỗng", build_tool_protocol([]) == "")


# ============================================================ 8. telemetry ghi

def test_telemetry_io() -> None:
    print("\n[8] telemetry record / export / stats")

    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        old_dir, old_file, old_gold, old_dedup = (
            telemetry.DATA_DIR,
            telemetry.LOG_FILE,
            telemetry.GOLD_FILE,
            telemetry._DEDUPER,
        )
        telemetry.DATA_DIR = Path(tmp)
        telemetry.LOG_FILE = Path(tmp) / "telemetry.jsonl"
        telemetry.GOLD_FILE = Path(tmp) / "gold.jsonl"
        telemetry._DEDUPER = None
        try:
            r1 = telemetry.record(
                user_text="hỏi về tỉ số trận đấu tối qua",
                answer="Trận đó tỉ số 2-1, đội nhà thắng ở phút 89 sau pha phản công nhanh.",
                lang="vi",
                provider="groq",
                model="llama-3.3",
                ttft_ms=320,
                total_ms=1500,
                tool_trace=[{"name": "fetch_url", "ok": True}],
                system_prompt="Bạn là CRAZYTOP",
            )
            check("ghi được mẫu", r1.get("ok") is True, str(r1))
            check("mẫu đủ chất lượng", r1.get("quality", 0) >= 0.55, str(r1))

            r2 = telemetry.record(
                user_text="hỏi về tỉ số trận đấu tối qua",
                answer="Trận đó tỉ số 2-1, đội nhà thắng ở phút 89 sau pha phản công nhanh.",
                lang="vi",
                provider="groq",
            )
            check("mẫu trùng bị loại", r2.get("skipped") == "duplicate", str(r2))

            r3 = telemetry.record(
                user_text="key sk-abcdefghijklmnopqrstuvwx của mình",
                answer="Mình không đọc key của bạn. Bạn gửi nội dung cần xử lý thôi nhé.",
                lang="vi",
                provider="local",
            )
            check("mẫu có key vẫn ghi được", r3.get("ok") is True, str(r3))

            raw = telemetry.LOG_FILE.read_text(encoding="utf-8")
            check("key không lọt vào file", "sk-abcdefghijklmnopqrstuvwx" not in raw)
            check("có nhãn [KEY]", "[KEY]" in raw)

            st = telemetry.stats()
            check("stats đếm đúng", st["total"] == 2, str(st))
            check("stats có by_provider", st["by_provider"].get("groq") == 1, str(st))

            ex = telemetry.export_sft()
            check("export chạy", ex.get("ok") is True, str(ex))
            check("export có mẫu", ex.get("kept", 0) >= 1, str(ex))
            gold = telemetry.GOLD_FILE.read_text(encoding="utf-8").strip().splitlines()
            check("gold đúng schema messages", "messages" in json.loads(gold[0]))
        finally:
            telemetry.DATA_DIR = old_dir
            telemetry.LOG_FILE = old_file
            telemetry.GOLD_FILE = old_gold
            telemetry._DEDUPER = old_dedup


# ============================================================ 9. quyết định cấu hình

def test_decisions() -> None:
    """3 quyết định của chủ dự án phải được mã hoá đúng vào code."""
    from crazytop_ai.config import DEFAULT_ORDER, RouterConfig

    print("\n[9] quyết định cấu hình (corpus / hedge / thứ tự)")

    # ① corpus = lấy TẤT CẢ
    old = telemetry.CORPUS_POLICY
    try:
        telemetry.CORPUS_POLICY = "all"
        check("all: gemini vào tập train", telemetry.is_trainable("gemini", 0.9) is True)
        check("all: local vẫn vào", telemetry.is_trainable("local", 0.9) is True)
        check("all: điểm thấp vẫn bị loại", telemetry.is_trainable("gemini", 0.1) is False)

        telemetry.CORPUS_POLICY = "open_weight"
        check("open_weight: gemini bị loại", telemetry.is_trainable("gemini", 0.9) is False)
        check("open_weight: groq được nhận", telemetry.is_trainable("groq", 0.9) is True)
        check("open_weight: ollama được nhận", telemetry.is_trainable("ollama", 0.9) is True)
    finally:
        telemetry.CORPUS_POLICY = old

    # ② thứ tự: Gemini trước Groq (Groq free TPM thấp, xếp đầu là 429 ở câu 3)
    check("thứ tự: phần tử đầu là gemini", DEFAULT_ORDER[0] == "gemini", str(DEFAULT_ORDER[:3]))
    check("thứ tự: groq đứng sau cerebras", DEFAULT_ORDER.index("groq") > DEFAULT_ORDER.index("cerebras"))
    check("thứ tự: ollama cuối cùng", DEFAULT_ORDER[-1] == "ollama")
    check("thứ tự: đủ 6 nhà", len(DEFAULT_ORDER) == 6, str(DEFAULT_ORDER))

    # ③ hedge: auto = riêng bật, nhóm tắt
    from app.brain import Brain

    b = Brain()
    b._hedge_mode = "auto"
    check("hedge auto: private = bật", b._use_hedge("private") is True)
    check("hedge auto: group = tắt", b._use_hedge("group") is False)
    check("hedge auto: channel = tắt", b._use_hedge("channel") is False)
    check("hedge auto: rỗng = coi như private", b._use_hedge("") is True)

    b._hedge_mode = "on"
    check("hedge on: nhóm cũng bật", b._use_hedge("group") is True)
    b._hedge_mode = "off"
    check("hedge off: private cũng tắt", b._use_hedge("private") is False)

    # cấu hình mặc định đọc từ env phải khớp tài liệu
    cfg = RouterConfig()
    check("cfg.hedge_mode mặc định = auto", cfg.hedge_mode == "auto", cfg.hedge_mode)
    check("cfg.hedge_delay = 1.2", abs(cfg.hedge_delay - 1.2) < 1e-6, str(cfg.hedge_delay))
    check("cfg.hedge_candidates = 2", cfg.hedge_candidates == 2, str(cfg.hedge_candidates))


# ============================================================ main

def main() -> int:
    print("=" * 70)
    print("CRAZYTOP BRAIN v3.0 — self test (không cần mạng, không cần API key)")
    print("=" * 70)
    test_extract()
    test_stream_filter()
    test_redact()
    test_quality()
    test_dedup()
    test_context()
    test_protocol()
    test_telemetry_io()
    test_decisions()

    print("\n" + "=" * 70)
    total = PASS + FAIL
    print(f"KẾT QUẢ: {PASS}/{total} pass, {FAIL} fail")
    if FAILS:
        print("\nChi tiết lỗi:")
        for f in FAILS:
            print(f"  - {f}")
        return 1
    print("Tất cả test pass.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
