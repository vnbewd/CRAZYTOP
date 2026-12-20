# CẬP NHẬT LOG v2 — schema log + export/clean + bộ đề 200

> Phiên bản: log-schema v2 (`ct-turn/2`) · ngày 20/12/2026
> Áp cho CRAZYTOP đang chạy trên VPS (`/opt/crazytop`, service `crazytop` + `crazytop-bot`).

---

## 0. Tóm tắt 1 phút

Làm 3 việc bạn yêu cầu, đã xong và đã test:

| Việc | Kết quả |
|---|---|
| **Schema log** | `core/turnlog.py` — mỗi lượt là 1 dòng SQLite có `turn_id`, `session_id`, `route`, `task`, `ring0_sha`, `signals`, `label`, `split`… thay cho JSONL phẳng cũ |
| **Script export/clean** | `tools/export_clean.py` — `stats / export / clean / run / golden / prune`, ghi đúng `training/dataset/raw_pairs.jsonl` mà `autotrain.py build` đang đọc |
| **Bước 1 (bộ đề)** | `training/golden_set.jsonl` từ **19 → 200 đề**, 8 loại việc × vi/en/zh, tự kiểm từng đề |

Test: **8/8 pass** (`python3 -m unittest discover -s tests -p 'test_logv2.py'`), không cần mạng, không cần GPU.
Bộ đề: mọi đề đạt 100/100 với câu trả lời mẫu và **< 100 với câu trả lời rác** — nghĩa là đề có tác dụng phân biệt, không phải đề trang trí.

---

## 1. Vì sao phải đổi schema (chỗ cũ hỏng ở đâu)

`data/telemetry.jsonl` cũ ghi được, nhưng không dùng được để train nghiêm túc:

| Vấn đề của bản cũ | Hậu quả thật | Bản v2 sửa bằng |
|---|---|---|
| Không có `turn_id` / `session_id` | Không nối được lượt trước với lượt sau → không biết người dùng có hỏi lại, chửi, hay khen | 2 cột + `close_open_turns()` gắn tín hiệu |
| Không có `route` / `task` | Không biết mẫu do skill nào trả lời, không lọc được theo mảng, không train được router | `route`, `skills`, `task`, `model_fp` |
| Nhét cả system prompt 10–20KB vào **từng** dòng | 1.000 mẫu = 10–20MB, và không biết mẫu sinh ra dưới prompt nào | Chỉ lưu `ring0_sha` + `ring0_len` + `prompt_sha` |
| `trainable` chốt cứng lúc ghi | Đổi ngưỡng chất lượng là dữ liệu cũ sai theo, phải viết lại lịch sử | Chỉ lưu `quality` thô, export mới quyết định |
| Không có `signals` | Không phân biệt được "trả lời tốt" và "trả lời bị sửa lại" | `signals` {reask, corrected, thanked, confused, thumbs…} |
| Không có `label` / `split` / `export_batch` | Không biết mẫu nào đã vào tập nào, không tái lập được dataset | 5 cột + lô xuất có tên |
| Lưu `user_id` thật | Lộ danh tính khi gửi file log cho người khác | `chat_hash = sha256(salt + user_id)[:16]` |

Nguyên tắc giữ nguyên: **che PII trước khi ghi**, không "ghi rồi xoá sau".

---

## 2. File mới (chỉ thêm, không sửa file cũ)

```
core/turnlog.py              schema v2 + ghi/đọc/tín hiệu/nhãn/prune
tools/log_schema.sql         DDL để soi / tự tạo DB bằng sqlite3
tools/migrate_log_v1.py      bê data/telemetry.jsonl cũ sang DB v2
tools/export_clean.py        export + clean + đề xuất đề eval
tools/gen_golden.py          sinh lại bộ 200 đề (chạy lại ra y hệt)
tests/test_logv2.py          8 test: che PII, ghi log, tín hiệu lượt sau, export/clean, bộ đề
training/golden_set.jsonl    BỘ ĐỀ MỚI 200 mục
training/golden_set.v1.jsonl BỘ ĐỀ CŨ 19 mục (giữ để so sánh)
CAP_NHAT_LOG_V2.md           file này
```

Không chạm: `app/*.py` cũ, `bot/*.py` cũ, `core/system_prompt*.txt`, `data/bot.sqlite3`, `training/autotrain.py`.

---

## 3. Cài vào project (5 phút)

```bash
cd /opt/crazytop
# 1) giải nén đè (chỉ thêm file mới + golden_set.jsonl; bản 19 đề đã có trong .v1)
unzip -o crazytop-log-v2.zip

# 2) tạo DB + soi thử
.venv/bin/python3 -c "from core import turnlog; print(turnlog.init())"

# 3) bê log cũ sang (chạy thử trước)
.venv/bin/python3 tools/migrate_log_v1.py --dry-run
.venv/bin/python3 tools/migrate_log_v1.py

# 4) test
.venv/bin/python3 -m unittest discover -s tests -p 'test_logv2.py' -v
```

### 3.1. Sửa `app/server.py` — đúng 2 chỗ

**Chỗ 1** — import (đặt cạnh import telemetry cũ):

```python
try:
    from core import turnlog  # log v2
except Exception as _tl:  # noqa: BLE001
    turnlog = None
    print(f"[turnlog] tắt: {_tl}")
```

**Chỗ 2** — trong endpoint `/chat`, ngay đầu hàm (trước khi gọi model):

```python
if turnlog is not None:
    turnlog.close_open_turns(
        session_id=getattr(body, "session_id", "") or "",
        user_id=body.user_id,
        next_user_text=body.message,
    )
```

**Chỗ 3** — bỏ/thay lời gọi `telemetry.record(...)` hiện tại:

```python
if turnlog is not None and answer:
    turnlog.log_turn(
        user_text=body.message,
        answer=answer,
        lang=lang,
        provider=brain.provider,
        model=model,
        ttft_ms=(time.monotonic() - t0) * 1000,
        skills=skills.names(chosen),
        tool_trace=trace,
        system_prompt=messages[0].get("content", "") if messages else "",
        user_id=body.user_id,
        session_id=getattr(body, "session_id", "") or "",
        route=f"brain:{brain.provider}",
    )
```

Giữ nguyên `telemetry.record` cũ cũng được (chạy song song 1–2 tuần rồi tắt) — nhưng **đừng** để cả hai cùng ghi nếu bạn thấy file phình; dữ liệu v1 migrate được bất cứ lúc nào.

### 3.2. Nếu bot Telegram trả lời **không** qua `/chat`

Chỗ nào bot gọi model và trả tin cho người dùng (`bot/handlers.py`), bọc đúng 2 lời gọi như trên, thêm `role_src="telegram"` và `session_id=f"tg:{chat_id}"`:

```python
turnlog.close_open_turns(session_id=f"tg:{chat_id}", next_user_text=message.text or "")
...
turnlog.log_turn(user_text=message.text or "", answer=answer, lang=lang,
                 provider=prov, model=model, user_id=message.from_user.id,
                 session_id=f"tg:{chat_id}", role_src="telegram",
                 route=f"bot:{prov}", task=None)
```

`task=None` thì tự đoán theo từ khoá (video_script / caption_social / football_stats / translate / research_brief / qa_summary / pipeline_code / title_hook).

### 3.3. Biến môi trường (tuỳ chọn, mặc định đã an toàn)

| Biến | Mặc định | Ý nghĩa |
|---|---|---|
| `CRAZYTOP_TURNLOG` | `1` | `0` = tắt hẳn |
| `CRAZYTOP_TURNLOG_TEXT` | `1` | `0` = **không lưu nội dung chữ**, chỉ hash + độ dài (dùng khi khách không đồng ý lưu) |
| `CRAZYTOP_TURNLOG_MIN_QUALITY` | `0.55` | ngưỡng để `stats` báo "đủ chất lượng" |
| `CRAZYTOP_TURNLOG_DB` | `data/turnlog.sqlite3` | đổi chỗ đặt DB |
| `CRAZYTOP_TURNLOG_SALT` | tự sinh `data/.turnlog_salt` | salt để băm user_id |

---

## 4. Vận hành: mỗi ngày/ mỗi tuần

```bash
# 1) xuất + làm sạch + đề xuất đề (một lệnh)
.venv/bin/python3 tools/export_clean.py run

# 2) xem log đang có gì
.venv/bin/python3 tools/export_clean.py stats
```

Kết quả:

```
training/dataset/raw_pairs.jsonl     ← autotrain.py build ĐỌC FILE NÀY
training/dataset/raw_pairs.raw.jsonl ← bản thô trước khi lọc (để so)
training/dataset/report.clean.json   ← giữ bao nhiêu, loại vì sao
training/sft_clean.jsonl             ← {"messages":[...]} dùng trực tiếp nếu cần
training/golden_candidates.jsonl     ← câu hỏi thật lặp lại mà bộ đề chưa phủ
```

Sau đó vẫn là vòng cũ, không đổi:

```bash
.venv/bin/python3 training/autotrain.py build
.venv/bin/python3 training/autotrain.py status
```

Cron gợi ý (đặt sau `autotrain` 03:30):

```cron
15 3 * * * cd /opt/crazytop && .venv/bin/python3 tools/export_clean.py run >> /var/log/crazytop-export.log 2>&1
```

> `report.clean.json` **không** ghi đè `report.json` của autotrain — hai file riêng để bạn đối chiếu "log lọc còn bao nhiêu" với "build giữ bao nhiêu".

### Tín hiệu chất lượng miễn phí (mới)

Lượt trước bị chính người dùng sửa ("sai rồi", "làm lại", "wrong") hoặc hỏi lại gần y câu cũ → tự động gắn `corrected` / `reask` và **bị loại khi clean**. Không cần model chấm, không tốn token.

Muốn giữ cả mẫu bị sửa (để phân tích): `clean --keep-corrected`.

### Xoá dữ liệu cũ

```bash
.venv/bin/python3 tools/export_clean.py prune --days 90          # giữ mẫu đã gắn nhãn + holdout
.venv/bin/python3 tools/export_clean.py prune --days 90 --drop-labeled
```

---

## 5. Bộ đề 200 — dùng thế nào

### 5.1. Vì sao 19 → 200

19 đề: một đề hỏng = lệch 5,3 điểm; không phân biệt được "model khá hơn" với "may mắn". Bộ mới:

| Ngôn ngữ | Số đề |
|---|---|
| vi | 100 |
| en | 73 |
| zh | 27 |

| Loại việc | Số đề |
|---|---|
| video_script | 27 |
| title_hook | 25 |
| caption_social | 27 |
| football_stats | 25 |
| research_brief | 23 |
| qa_summary | 27 |
| pipeline_code | 24 |
| translate | 22 |

Vẫn giữ nguyên schema từng dòng (`id, lang, task, prompt, needs, min_words, max_words, needs_numbers, forbid_openings, max_hashtags`) — `autotrain.py eval` đọc được ngay, không sửa code.

### 5.2. Chạy eval (bắt buộc đặt lại baseline)

Điểm trung bình của 200 đề **không so được** với 19 đề cũ. Sau khi đổi bộ:

```bash
# đặt baseline mới bằng model đang chạy
.venv/bin/python3 training/autotrain.py eval --model qwen2.5:3b --set-baseline

# sau đó mới so sánh
.venv/bin/python3 training/autotrain.py eval --model crazytop-lora:3b --strict
```

Muốn chấm lại bằng bộ cũ để đối chiếu lịch sử:

```bash
AUTOTRAIN_GOLDEN=training/golden_set.v1.jsonl .venv/bin/python3 training/autotrain.py eval --model qwen2.5:3b
```

### 5.3. Sinh lại / sửa bộ đề

```bash
.venv/bin/python3 tools/gen_golden.py            # sinh lại 200 (ra y hệt, có seed theo index)
.venv/bin/python3 tools/gen_golden.py --check    # kiểm file đang có
.venv/bin/python3 tools/gen_golden.py --count    # xem phân bố
```

`gen_golden.py` từ chối ghi nếu có: id trùng, prompt gần trùng (simhash), regex `needs` hỏng, `min_words > max_words`, hoặc **đề không thể đạt 100 bằng câu trả lời mẫu**.

Muốn thêm đề tay: thêm 1 dòng JSON vào `training/golden_set.jsonl`, chạy `--check` để kiểm.

### 5.4. Từ log thật ra đề mới

`tools/export_clean.py golden` gom câu hỏi thật lặp lại (≥2 lần, gần trùng câu chữ) mà bộ đề chưa phủ → `training/golden_candidates.jsonl`. Đây chỉ là **ứng viên**: bạn điền `needs` / `min_words` rồi mới dán vào `golden_set.jsonl`. Máy không tự thêm đề, tránh việc bộ đề phình bằng câu hỏi rác.

---

## 6. Luật không phá (giữ nguyên như AUTOTRAIN.md)

1. **< 300 mẫu sạch thì không train.** Log v2 chỉ giúp có mẫu sạch, không thay đổi ngưỡng này.
2. **Đóng băng Ring 0 khi train.** v2 đã ghi `ring0_sha` từng mẫu — lệch sha giữa các mẫu = đã đổi prompt giữa đường, phải train lại.
3. **Đừng để 1 ngôn ngữ > 80%.** `clean` tự cắt bớt (tắt bằng `--no-balance`).
4. **Không bịa mẫu.** `clean` chỉ lọc, không sinh thêm, không sửa nội dung.
5. **Muốn dạy kiến thức mới → skill `.md` / `knowledge/`**, không phải train.
6. **Không train để dạy dữ kiện mới.** Train chỉ sửa giọng / format.

---

## 7. Nghiệm thu sau khi deploy (làm đúng thứ tự)

```bash
# 1) service sống
curl -s localhost:8100/health | head -c 200

# 2) gửi 2 tin vào bot (1 tin bình thường, 1 tin rồi sửa lại "sai rồi")
.venv/bin/python3 tools/export_clean.py stats
#    → total tăng, by_task có mục, by_status có closed

# 3) kiểm 1 lượt bị sửa lại có bị loại khi clean
.venv/bin/python3 tools/export_clean.py run
#    → report.clean.json: dropped có "user_corrected" hoặc "user_reask"

# 4) kiểm raw_pairs đúng format autotrain
head -3 training/dataset/raw_pairs.jsonl
#    → {"user":..., "assistant":..., "lang":..., "task":..., "src":...}

# 5) build thử (chưa train)
.venv/bin/python3 training/autotrain.py build
.venv/bin/python3 training/autotrain.py status
```

Kỳ vọng: `stats` ra số; `report.clean.json` có `dropped` / `by_lang` / `warnings`; `build` chạy không lỗi và report của nó ghi nguồn `turnlog`.

---

## 8. Rollback

- Log v2 chỉ là **file mới**. Bỏ 2 lời gọi `turnlog.*` trong `app/server.py` là quay lại telemetry cũ; `data/telemetry.jsonl` không bị sửa.
- DB `data/turnlog.sqlite3` xoá được bất cứ lúc nào (mất lịch sử log, bot không ảnh hưởng).
- Bộ đề: `cp training/golden_set.v1.jsonl training/golden_set.jsonl` → về 19 đề, và chạy `eval --set-baseline` lại.

---

## 9. Giới hạn phải nói thẳng

- Bản này **chưa train gì**. Nó làm cho dữ liệu đúng ngay từ đầu; train vẫn cần GPU (Kaggle/Colab/4090) như AUTOTRAIN.md.
- `quality` là heuristic (độ dài, mở bài, lặp từ, ngôn ngữ, tool lỗi). Muốn điểm "hay/dở" thật thì chấm offline bằng model mạnh rồi ghi vào `label_score` (`turnlog.label_turn`) — chưa làm vì nó tốn tiền token, và chưa cần ở mốc này.
- Test chạy trên Python 3.12 của máy này, không chạy trên VPS của bạn, không chạy với Telegram thật. Phần SQLite/PII/lọc là thuần Python nên rủi ro thấp, nhưng vẫn nên làm mục 7 trên VPS trước khi tin.
