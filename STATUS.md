# STATUS — CRAZYTOP

- **Phiên bản hiện tại:** v3.3.1 (always-on + vá xuất file .txt)
- **Cập nhật lần cuối:** 2026-12-19
- **Bộ test:** `bash tests/run_all.sh` → 8 bộ, **675 mục**, tất cả qua.

## Đã làm trong v3.3.1 (20/12/2026) — always-on

1. **Agent luôn bật** (theo mô hình "always-on agents"): bảng `timers` / `events` / `outbox`
   bền trong SQLite, `app/cycle.py` một nhịp = nhặt việc + chạy + xếp tin + retry,
   `app/worker.py` vòng nền có nhịp tim, `GET /agent/stats` cho biết sống/chết.
2. **API mới**: `/agent/timers` (POST/GET), `/agent/events` (dedupe_key), `/agent/outbox`
   (POST/GET + `/{id}/sent` + `/{id}/failed`), `/cycle/run` chạy tay.
3. **Bot**: `/nhac <việc> sau N phút|giờ` · `/hen` · `/huyhen`; outbox gửi được cả **file**.
4. **Vá lỗi thật — xuất .txt ra lời người dùng**: `_ask_export_content` gọi não `mode=export`
   (3 prompt × 2 mức), cắt phần chép lại yêu cầu, giữ phần nội dung; `export_text(question, content)`
   không còn so nội dung với chính nó nên **không cắt mất đoạn cuối**; route `/export/text`
   truyền `request` riêng thay vì truyền `text` hai lần.
5. **3.3.1**: hiểu `5p`/`30p`/`2h`/`1 tiếng`; `run_all.sh` tự dùng `.venv/bin/python`;
   version 3.3.1 ở `bot/__init__.py`, `/health`, `/agent/stats`.
6. **Test mới**: `tests/test_alwayson.py` — 71 mục, gồm bật worker thật rồi chờ nó tự chạy
   việc hẹn giờ, và bài "không cắt mất phần cuối" của file .txt.

## Đã làm trong v3.1

1. **Ring 0 song ngữ**: `core/system_prompt.en.txt` (EN, mặc định) + `core/system_prompt.txt` (VI, để rollback).
   Đo: 3.770 → 2.153 token cho khối Ring 0 (~43%). Bật/tắt: `CORE_PROMPT_LANG=vi|en`.
   Có fallback: thiếu file EN → tự lùi VI.
2. **Eval tự động sau train**: `auto_eval_after_train()` trong `training/autotrain.py`,
   gọi sau khi train xong, ghi `last_eval/score/baseline_score/delta` vào `state.json`.
   Cờ `--no-eval` để tắt, `--notify --admin-id` để báo khi điểm tụt. API chết → `eval=skipped`, job vẫn OK.
3. **AI nhớ việc đang dở**: bảng `tasks` + khối "OPEN TASKS" trong system prompt (trước Ring 3)
   + 3 tool `task_save` / `task_list` / `task_done`.
4. **Phân quyền + chính sách dữ liệu**: `core/auth.py`, `core/policy.py`, `/policy` (owner),
   `/teach` lọc theo policy, mask CCCD/SĐT/ngày sinh/họ tên/địa chỉ, migration bảng `persons`.

## Lỗi thật đã sửa

- `bot/i18n.py`: hàm `t(lang, key, ...)` trùng tên tham số `key` → `/policy <k> <v>` crash khi lưu. Đổi thành `msg_key`.
- `bot/teach.py`: `ten=Nam` bị bỏ, phải hỏi lại tên. Nay lấy luôn `full_name` làm tên gọi.
- `core/prompt.py`: thiếu fallback khi file Ring 0 EN không tồn tại.

## File đã chạm

Mới: `core/auth.py`, `core/policy.py`, `core/system_prompt.en.txt`, `tests/test_policy.py`, `CAP_NHAT_v3.1.md`
Sửa: `core/prompt.py`, `core/memory.py`, `app/server.py`, `app/tools.py`, `training/autotrain.py`,
`bot/teach.py`, `bot/repo.py`, `bot/main.py`, `bot/i18n.py`, `bot/locales/*`, `tests/test_autotrain.py`, `tests/run_all.sh`

## Chưa kiểm được (môi trường)

- Train/eval trên GPU thật — mới test bằng GPU giả lập + API giả.
- Telegram thật — luồng `/policy`, `/teach` test bằng bot giả lập.
- Hành vi model sau khi Ring 0 đổi sang EN — cần model thật + vài trăm lượt.

## Đã loại trừ / không phải nguyên nhân

- Sai khác bản dịch Ring 0 không làm lệch logic: mọi marker / tiêu đề khối vẫn khớp §4/§6/§11 (test kiểm marker).

## Việc có thể làm tiếp

- Đo A/B hành vi Ring 0 EN vs VI trên model thật (log 100–200 lượt, so tỉ lệ trả lời đúng ý).
- Thêm lệnh `/tasks` cho chủ bot xem nhanh việc đang dở (hiện chỉ model tự gọi tool).
- `teach.retention_days` mới có biến cấu hình, chưa có job dọn dữ liệu cũ theo hạn.

## Vá lần 2 (đóng gói lại, cùng ngày)

- `bot/config.py` `_env()`: giá trị rỗng trong `.env` (vd `BOT_DB=`) → dùng mặc định
  (trước đây `Path("")` = "." → `sqlite3.OperationalError: unable to open database file`).
- Cùng lỗi đã vá ở `core/memory.py` (MEMORY_DB), `app/tools.py` (NOTES_DB),
  `training/autotrain.py` (AUTOTRAIN_DB, AUTOTRAIN_ENV).
- `/health` báo `version: 3.1`, `bot.__version__ = 3.1.0`.

## Đã kiểm lần 2 (thật, trong môi trường này)

- Giải nén v3.0 → đè zip v3.1 → `bash tests/run_all.sh`: **572/572 qua**.
- `uvicorn app.server:app` → `GET /health` = **200**, version 3.1.
- `python3 -m bot.main` với .env cũ (có `BOT_DB=` rỗng): mở được `data/bot.sqlite3`,
  i18n OK, handlers + teach registered; chỉ dừng ở bước gọi Telegram vì token giả.
- Migration trên DB cũ: tạo `persons` (đủ 11 cột), `policies`, `work`; bảng cũ giữ nguyên.


## Vá lần 3 — 3.1.1 (19/12/2026): `/policy` không chạy

**Triệu chứng**: gõ `/policy` trong Telegram → bot trả "Xin lỗi, mình không thể thực hiện
yêu cầu này." (câu của model), không ra bảng chính sách.

**Nguyên nhân**: trong `bot/handlers.py`, `teach.register(bot)` được gọi **sau**
handler `on_text` (`content_types=["text"]`). Handler này bắt **mọi** tin nhắn chữ và
không có filter lệnh, nên `/policy`, `/teach`, `/who` bị nó nuốt trước khi tới handler
thật, rồi bị đẩy sang AI → model thấy chuỗi lạ nên từ chối.

**Đã sửa**:
- `bot/handlers.py`: gọi `teach.register(bot)` **trước** khi đăng ký mọi handler khác
  (ngay sau khi lấy `get_me()`), bỏ lời gọi ở cuối `register()`.
- `bot/teach.py`: chưa có `CRAZYTOP_OWNER_ID`/`ADMIN_CHAT_ID` trong `.env` thì báo rõ
  cách bật (kèm ID của người đang gõ), thay vì chỉ nói "chỉ dành cho chủ bot".
- `bot/teach.py`: bảng `/policy` không còn gắn nhãn "chặn" cho khoá số
  (`teach.max_fields = 8` trước đây hiện sai là "chặn").
- `bot/locales/{vi,en,zh}.json`: thêm key `policy.no_owner`.
- `bot/__init__.py`: `__version__ = 3.1.1`.

**Đã kiểm (mô phỏng dispatch của telebot, không cần Telegram thật)**:
- Bản cũ: `/policy` rơi vào `on_text` → FAIL. Bản vá: rơi vào `cmd_policy` → PASS.
- Gọi thật `cmd_policy` với chủ bot: ra đủ bảng chính sách (10 khoá).
- Chưa cấu hình chủ: ra hướng dẫn thêm `CRAZYTOP_OWNER_ID=<id>`.
- Người lạ khi đã có chủ: "Lệnh này chỉ dành cho chủ bot."
- `bash tests/run_all.sh`: 5/6 suite qua (283 + 44 + 71 + 48 + 62 = 508 bài);
  suite Autotrain hỏng vì bản giải nén mới thiếu `training/golden_set.jsonl` (file dữ liệu
  không nằm trong zip, trên VPS cũ vẫn còn nên chạy bình thường).
