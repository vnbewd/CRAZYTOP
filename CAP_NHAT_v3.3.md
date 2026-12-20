# CAP_NHAT_v3.3 — CRAZYTOP luôn bật (always-on) + vá xuất file .txt

**Phiên bản:** 3.3.1 (19–20/12/2026)
**Ý tưởng gốc:** bài "Building always-on agents" của Claude — agent không chỉ trả lời khi được
gọi, mà có *nhịp tim*, tự nhặt việc đã hẹn, tự chạy lại việc lỗi, có *hàng đợi bền* và tự dọn dẹp.
Bản này đem đúng mô hình đó vào CRAZYTOP, cộng thêm một lỗi thật của bạn: **model xuất file .txt
nhưng trong file lại là lời bạn nói**, không phải nội dung nó định viết.

---

## 1. Có gì mới trong 3.3

| Thành phần | Làm gì | Ở đâu |
|---|---|---|
| Bảng `timers` | Việc hẹn giờ bền trong SQLite: `pending → running → done/failed`, có `attempts`, `next_run_at` | `app/schemas.py` |
| Bảng `events` | Sự kiện đổ vào từ ngoài, có `dedupe_key` để không xử lý trùng | `app/schemas.py` |
| Bảng `outbox` | Hàng đợi tin nhắn **bền**: bot gửi hụt thì còn đó, gửi lại | `app/schemas.py` |
| `app/cycle.py` | Một nhịp = nhặt việc đến giờ + chạy + xếp tin vào outbox + retry việc lỗi | `app/cycle.py` |
| `app/worker.py` | Vòng lặp nền chạy theo `ALWAYS_ON_INTERVAL`, có **nhịp tim** cho `/agent/stats` | `app/worker.py` |
| API mới | `POST/GET /agent/timers`, `POST /agent/events`, `POST/GET /agent/outbox`, `POST /agent/outbox/{id}/sent`, `/failed`, `GET /agent/stats`, `POST /cycle/run` | `app/server.py` |
| Bot | `/nhac <việc> sau 5 phút` · `/hen` (xem việc đang chờ) · `/huyhen` · outbox gửi cả **file** chứ không chỉ chữ | `bot/handlers.py`, `bot/outbox.py` |

`/agent/stats` trả `{ticks, alive, last_tick, timers_pending, events_new, outbox_pending, running, version}` —
`alive=False` nghĩa là vòng quét đã chết, nhìn là biết ngay, không phải đoán.

### Biến môi trường mới (`.env`)

```
ALWAYS_ON=1                  # 0 = tắt vòng quét (API vẫn chạy)
ALWAYS_ON_INTERVAL=5         # quét mỗi 5 giây
ALWAYS_ON_STALE_SECONDS=60   # việc "running" quá lâu → trả về pending
ALWAYS_ON_RETRY_SECONDS=120  # nhịp thử lại việc lỗi
AGENT_RETRY_BACKOFF=60       # giãn cách sau mỗi lần hỏng
ALWAYS_ON_KEEP_DAYS=14       # giữ lịch sử outbox bao nhiêu ngày
```

---

## 2. Lỗi thật đã sửa (đúng cái bạn phàn nàn)

**Triệu chứng:** bảo bot "xuất file .txt nội dung bạn muốn viết" → file ra toàn **lời bạn nói**
(câu yêu cầu), có khi còn là câu xin lỗi của model.

**Nguyên nhân:** luồng xuất file coi câu trả lời của model là nội dung tài liệu, nhưng model
*chép lại yêu cầu*; lớp chống-chép trước đây chỉ so với "câu hỏi" nên khi xuất trực tiếp nó
so nội dung với chính nó → coi là chép → sinh lại → mất phần đuôi.

**Đã sửa:**
- `bot/handlers.py::_ask_export_content` — gọi não ở `mode=export`, 3 biến thể prompt × 2 mức
  "CHỈ viết nội dung, không chào, không nhắc lại yêu cầu"; nếu vẫn chép thì **cắt phần chép**,
  giữ phần nội dung thật; cùng lắm mới coi như rỗng và báo người dùng.
- `app/exporter.py::export_text(question, content)` — không còn so nội dung với chính nó;
  `question` rỗng thì bỏ hẳn bước chống-chép, nên **không cắt mất đoạn cuối** của tài liệu.
- `app/server.py /export/text` — truyền `request` (nếu client có) thay vì truyền `text` hai lần.

**Kiểm chứng:** `tests/test_export.py` (32 mục) + `tests/test_alwayson.py` mục "không cắt mất
phần cuối" đều qua — file .txt giờ giữ nguyên 100% nội dung model viết, và vẫn chặn trường hợp
model chỉ chép lại yêu cầu.

---

## 3. Vá phụ trong 3.3.1

- Hiểu thêm cách viết tắt tiếng Việt khi hẹn giờ: `5p`, `30p`, `2h`, `1 tiếng`, `5 phút`, `2 giờ 15 phút`.
- `/nhac` báo lại đúng mốc giờ đã hiểu, sai định dạng thì hỏi lại chứ không đoán bừa.
- `tests/run_all.sh` tự dùng `.venv/bin/python` nếu có (trước đây gọi `python3` hệ thống → suite
  API hỏng vì thiếu `fastapi`). Vẫn đổi được bằng `CRAZYTOP_PY=/duong/dan/python`.
- `bot/__init__.py` = `3.3.1`, `/health` và `/agent/stats` trả `3.3.1`.

---

## 4. Chạy thử trên máy bạn / VPS

```bash
# 1) giải nén, vào thư mục
unzip CRAZYTOP-v3.3.1.zip && cd CRAZYTOP

# 2) môi trường
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt      # có fastapi, uvicorn, pyTelegramBotAPI...

# 3) .env: copy từ .env.example rồi điền
#    BOT_TOKEN, CRAZYTOP_TOKEN (token nội bộ cho app), OLLAMA_URL/MODEL hoặc API key

# 4) chạy API (mặc định 127.0.0.1:8100)
.venv/bin/uvicorn app.server:app --host 127.0.0.1 --port 8100

# 5) chạy bot (terminal khác)
.venv/bin/python -m bot.main

# 6) kiểm tra vòng quét còn sống
curl -s http://127.0.0.1:8100/agent/stats
```

Thử luôn việc hẹn giờ trong Telegram:

```
/nhac uống nước sau 5 phút      → bot xác nhận, tới giờ tự nhắn lại
/hen                            → danh sách việc đang chờ
/huyhen                         → huỷ hết
/export_txt bài thơ về mẹ       → file .txt đúng nội dung (không phải lời bạn gõ)
```

---

## 5. Test

```bash
bash tests/run_all.sh
```

Kết quả bản này: **8/8 bộ qua — 675 mục kiểm**, gồm:

1. Lõi 4 vòng + i18n + tool an toàn
2. API server + vòng lặp tool (Ollama giả)
3. Bot Telegram — bấm qua từng màn
4. Autotrain — thu thập, lọc, eval, job, promote
5. Trả lời chảy — stream token, tách tin
6. Phân quyền + chính sách dữ liệu + `/teach`, `/policy`
7. **Xuất file .txt — đúng nội dung, không xuất lại lời người dùng**
8. **Always-on — hẹn giờ, sự kiện, outbox, nhịp tim** (có cả bài bật worker thật, chờ nó tự chạy)

---

## 6. Chưa kiểm được / cần bạn để ý

- Model thật (Ollama/Qwen) trên máy bạn: test dùng model giả, nên **chất lượng câu chữ** trong
  file .txt phụ thuộc model; logic "không xuất lại lời người dùng" thì đã khoá bằng test.
- Telegram thật: luồng `/nhac`, outbox gửi file mới test bằng bot giả lập.
- Nếu `ALWAYS_ON=1` mà `/agent/stats` thấy `alive=false`: xem log `[always-on]`, thường do
  token nội bộ sai hoặc DB khoá. Đặt `ALWAYS_ON=0` để tạm tắt vòng quét mà API vẫn phục vụ.
- Vòng quét và bot nên chạy **cùng một máy, cùng thư mục dữ liệu** (chung `agent.sqlite3`) thì
  outbox mới thấy việc của nhau. Chạy 2 máy thì phải trỏ chung DB.
