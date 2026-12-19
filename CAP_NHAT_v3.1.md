Chào bạn, mình đã patch thẳng vào CRAZYTOP bản v3.0 → giờ là **v3.1**. Dưới đây là 4 việc bạn yêu cầu, làm xong cái nào, đo được gì, và cách bật/tắt.

═══════════════════════════════════════════
1. Dịch Ring 0 sang tiếng Anh — ĐO ĐƯỢC ~43% token
═══════════════════════════════════════════
Đã tạo `core/system_prompt.en.txt` (bản dịch đầy đủ của `system_prompt.txt`), giữ nguyên 100% nội dung, chỉ đổi ngôn ngữ.

Đo thật (tokenizer cl100k_base):

| Bản | Byte | Token |
|---|---|---|
| VI (cũ) | 9.826 | **3.770** |
| EN (mới) | 8.628 | **2.153** |

→ giảm **1.617 token/lượt ≈ 43%** riêng khối Ring 0. Tiếng Việt nhiều dấu nên bị cắt vụn thành nhiều token hơn hẳn.

Bật/tắt (không cần sửa code):
- Mặc định: `en`
- Quay lại tiếng Việt ngay: thêm vào `.env` dòng `CORE_PROMPT_LANG=vi` rồi restart bot.
- Bản VI vẫn nằm nguyên trong `core/system_prompt.txt` (không xoá), và mình thêm **fallback**: nếu file EN thiếu/bị xoá thì tự lùi về VI, server không chết.
- Tiêu đề các khối Ring 1/Ring 3 tự đổi theo ngôn ngữ Ring 0 cho khớp (không còn cảnh model đọc "## NHỮNG KỸ NĂNG" trong khi Ring 0 nói "SKILLS").

⚠️ Lưu ý thật thà: đây là **giảm token của khối Ring 0**, không phải giảm 43% tổng chi phí — tổng còn phụ thuộc history + Ring 3 + câu trả lời. Hành vi model sau khi đổi ngôn ngữ prompt chưa được đo trên model thật (mình không có GPU ở đây) — bạn chạy thử vài ngày, nếu thấy bot trả lời "lệch" so với trước thì `CORE_PROMPT_LANG=vi` là rollback tức thì.

═══════════════════════════════════════════
2. Eval tự động sau mỗi lần train — XONG
═══════════════════════════════════════════
Trước đây: train xong phải tự gõ `autotrain.py eval`. Giờ: train xong (train trên GPU xong) là **tự chạy eval luôn** trên model vừa tạo, ghi lại điểm, so với baseline.

- Hàm mới `auto_eval_after_train()` trong `training/autotrain.py`, gọi ngay sau khi train thành công.
- Tự lấy file `.gguf` mới nhất trong `job/out/`, tự dò API (`http://127.0.0.1:8100`), chờ `/health` tối đa 60s.
- Ghi vào `state.json`: `last_eval`, `score`, `baseline_score`, `delta`; nối vào `history`.
- Lần eval đầu tiên tự làm mốc baseline; các lần sau mới tính `delta`.
- API không chạy → ghi `eval: skipped` + lý do rõ ràng, **không** làm fail cả job train.
- Muốn tắt: `autotrain.py train --no-eval`.
- Có cờ `--notify --admin-id <id>` để báo admin khi điểm tụt so baseline.

Máy không có GPU thì `train` vẫn chặn từ đầu như cũ (mã thoát 5) — eval chỉ chạy sau khi train thật sự xong.

═══════════════════════════════════════════
3. "AI không nhớ được công việc" — ĐÃ SỬA
═══════════════════════════════════════════
Nguyên nhân: bot chỉ nhớ **hội thoại** (Ring 3 = memory tìm theo từ khoá), còn "việc đang làm dở" thì không có chỗ nào lưu, nên sang ngày mới / chủ đề mới là mất.

Đã thêm 3 tầng:
1. **Bảng `tasks`** trong memory DB (open / doing / done), có mốc thời gian.
2. **Khối "VIỆC ĐANG DỞ / OPEN TASKS"** chèn vào system prompt **trước** khối bộ nhớ (§11 trong Ring 0 đã quy định thứ tự ưu tiên này) — mỗi lượt bot đều thấy việc còn dở, không phải nhớ lại từ hội thoại.
3. **3 tool** cho model tự dùng: `task_save`, `task_list`, `task_done`.

Cách dùng thực tế: cứ nói chuyện bình thường — "nhớ giúp mình đang làm cái tool Muse tới bước X", "việc nào còn dở?", "xong việc đó rồi" — model tự gọi tool. Không cần lệnh riêng.

═══════════════════════════════════════════
4. Phân quyền + chính sách dữ liệu (patch thẳng vào v3.0) — XONG
═══════════════════════════════════════════
Làm ở **tầng code**, không phải tầng prompt (đúng như bạn nói: viết "mày phải nghe lời" vào prompt là cách tệ nhất):

**`core/auth.py`** (mới)
- `role_of(uid)` → owner / admin / user, đọc từ `CRAZYTOP_OWNER_ID` + `CRAZYTOP_ADMIN_IDS` (vẫn nhận `ADMIN_CHAT_ID` cũ).
- `owner_only` / `admin_only` decorator: người lạ bị chặn **trước khi** handler chạy, không phụ thuộc model.
- Trả lời được cả Message lẫn CallbackQuery, lỗi gửi tin không làm crash handler.

**`core/policy.py`** (mới) — chủ bot quyết, code thi hành
- `privacy.full_name / dob / cccd / phone / address / note` = `allow|deny`
  (mặc định: địa chỉ **deny**, còn lại allow)
- `display.mask` = 1 → **luôn che** CCCD/SĐT/ngày sinh/họ tên/địa chỉ khi in ra chat
- `teach.max_fields` (mặc định 8), `teach.require_confirm` (mặc định 1 = hỏi xác nhận trước khi ghi), `teach.retention_days`
- Đổi là **có hiệu lực ngay**, không cần restart (mỗi lần đọc query DB, không cache).

**`/teach` đọc policy**
- Trường bị `deny` → **không lưu vào DB**, và bot nói rõ "trường này đang bị chặn" chứ không lặng lẽ bỏ.
- Câu xác nhận và `/who` đều in **bản đã che**: `012345678901` → `012******901`.

**`/policy` cho owner**
- `/policy` → xem toàn bộ chính sách kèm dấu ✅/⛔
- `/policy privacy.cccd deny` → chặn lưu CCCD
- `/policy privacy.address allow` → cho lưu địa chỉ
- `/policy reset privacy.cccd` (hoặc `/policy_reset`) → về mặc định
- Người không phải owner gõ → "Lệnh này chỉ dành cho chủ bot." (chặn ở code, không phải model tự chối)
- Giá trị sai (`maybe`, `display.mask=2`) → báo lỗi, **không** ghi vào DB.

**Migration DB**
- Bảng `persons` được tạo mới; nếu DB cũ đã có bảng này thiếu cột thì tự `ALTER TABLE` thêm `full_name, dob, cccd, phone, address, note, created, updated`.
- Chạy lặp lại nhiều lần vô hại, **dữ liệu cũ còn nguyên** (có test riêng cho việc này).

═══════════════════════════════════════════
5. Hai lỗi thật phát hiện được khi viết test (đã sửa)
═══════════════════════════════════════════
1. `t(lang, "policy.saved", key=..., value=...)` **crash** vì hàm `t()` có tham số tên `key` → trùng. Nghĩa là `/policy <key> <value>` sẽ chết ngay khi lưu nếu không sửa. Đã đổi tham số thành `msg_key`.
2. `/teach ten=Nam | sdt=...` → bắt hỏi lại tên dù đã có. Đã sửa: `ten=` được lấy luôn làm tên gọi.

═══════════════════════════════════════════
6. Kiểm chứng — 572 mục, 6 bộ test, tất cả qua
═══════════════════════════════════════════
```
bash tests/run_all.sh
```
```
1/6 Lõi 4 vòng + i18n + tool an toàn ......... 279/279
2/6 API server + vòng lặp tool ................. 48/48
3/6 Bot Telegram — bấm qua từng màn ............ 71/71
4/6 Autotrain — thu thập, lọc, eval, job .......  64/64
5/6 Trả lời chảy — stream token ................ 48/48
6/6 Phân quyền + chính sách + /teach, /policy .. 62/62
                                  TỔNG: 572 mục
```
Bộ 6 là mới: test riêng cho auth (chặn thật ở code), policy (đặt/đọc/xoá, giá trị sai), mask (CCCD/SĐT/ngày sinh/tên/địa chỉ), migration (DB cũ thiếu cột), `/teach` + `/policy` chạy qua Telegram giả lập.

Bonus: bộ 4 có thêm 8 mục cho eval tự động — gồm cả case **API chết → eval=skipped, job vẫn thành công** và case **API sống → eval=done, baseline giữ nguyên, có delta**.

═══════════════════════════════════════════
7. Cách đưa lên VPS (an toàn)
═══════════════════════════════════════════
```bash
# 1. Backup trước (quan trọng)
cd ~/CRAZYTOP    # thư mục bot trên VPS
cp .env .env.bak.$(date +%F-%H%M)
cp -r data data.bak.$(date +%F-%H%M)

# 2. Chép code mới lên (giải nén đè, KHÔNG chép .env)
# 3. Thêm biến môi trường vào .env nếu muốn cấu hình rõ:
#    CORE_PROMPT_LANG=en
#    CRAZYTOP_OWNER_ID=<id Telegram của bạn>
#    CRAZYTOP_ADMIN_IDS=<id,id>
# 4. Restart
systemctl restart crazytop     # hoặc: python -m bot.main
# 5. Kiểm tra
#    gõ /policy  trong chat → phải thấy bảng chính sách
#    gõ /policy privacy.cccd deny → phải trả "Đã đặt ... có hiệu lực ngay"
```

⚠️ Bản zip này **không kèm `.env`** và **không kèm DB** (`.db`, `.sqlite3`) — mình không muốn token với dữ liệu người dùng của bạn đi lòng vòng. Cứ giữ nguyên `.env` + `data/` đang chạy trên VPS.

═══════════════════════════════════════════
8. Mình CHƯA kiểm được gì (nói trước cho khỏi bất ngờ)
═══════════════════════════════════════════
- Chưa chạy được trên GPU thật (máy này không có) → phần train + eval sau train mới test bằng GPU giả lập + API giả, chưa phải model thật.
- Chưa chạy bot thật với Telegram thật ở đây được (không có token) → toàn bộ luồng `/policy`, `/teach` test bằng Telegram giả lập trong bộ 6.
- Chưa đo hành vi model sau khi Ring 0 chuyển sang EN (cần model thật + vài trăm lượt).

Bạn chạy `bash tests/run_all.sh` trên VPS rồi gõ `/policy` thử một lần là biết ngay có đúng không. Có gì lệch, gửi mình đoạn log là mình chỉnh.

═══════════════════════════════════════════
9. Vá thêm (bản đóng gói lại) — 2 lỗi thật khi DÁN ĐÈ lên 3.0
═══════════════════════════════════════════
Mình đã dựng lại đúng tình huống "giải nén đè lên 3.0" rồi chạy thử, phát hiện:

**Lỗi 1 — `.env` có dòng rỗng `BOT_DB=` là bot chết ngay:**
```
sqlite3.OperationalError: unable to open database file
```
Nguyên nhân: đọc env ra chuỗi rỗng → `Path("")` = thư mục hiện tại → sqlite3 không mở được.
Lỗi này có từ 3.0, chỉ chờ dòng cấu hình rỗng là nổ.
Đã sửa: `bot/config.py`, `core/memory.py`, `app/tools.py`, `training/autotrain.py`
— dòng rỗng giờ được coi là "chưa đặt", tự dùng đường dẫn mặc định.

**Lỗi 2 — `/health` vẫn báo version 3.0** → đã lên `3.1`, để bạn nhìn log biết chắc đã nạp bản mới
(`bot/__init__.py` __version__ = 3.1.0).

**Đã kiểm lại sau khi vá:** 572/572 mục test qua; API server khởi động, `GET /health` → 200;
bot nạp .env → mở DB → đăng ký handler → tới bước gọi Telegram (mình dùng token giả nên dừng ở đó, đúng như dự kiến).

═══════════════════════════════════════════
10. Dán đè đúng cách (3 bước)
═══════════════════════════════════════════
```bash
cd ~/CRAZYTOP
cp .env .env.bak.$(date +%F-%H%M) && cp -r data data.bak.$(date +%F-%H%M)   # 1. backup
unzip -o ~/CRAZYTOP_v3.1.zip -d ~            # 2. đè (giữ nguyên .env + data/)
#    -> hỏi ghi đè: chọn A (All) / hoặc dùng: unzip -o ... -x 'CRAZYTOP/.env'
systemctl restart crazytop && curl -s localhost:8100/health   # 3. restart + xem version 3.1
```
- Đừng giải nén ra thư mục MỚI rồi chạy ở đó: sẽ thiếu `data/`, `deploy/*.service`, `training/*.jsonl`.
- Không cần `pip install` lại: `requirements.txt` y nguyên 3.0.
- Không cần chạy migration tay: bảng `persons` / `policies` / `work` tự tạo, cột thiếu tự `ALTER TABLE`, dữ liệu cũ giữ nguyên.
- `/policy` dùng được ngay nếu `.env` có `ADMIN_CHAT_ID` (cũ) hoặc `CRAZYTOP_OWNER_ID` (mới).
