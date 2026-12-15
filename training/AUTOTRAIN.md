# AUTOTRAIN — vòng tự train cho CRAZYTOP (chạy trên VPS, train trên GPU)

> Đọc mục 12 của `HANDOFF_CRAZYTOP_Tier1.txt` trước. File này là **cách làm cụ thể**,
> không phải lý thuyết: 1 tool duy nhất `training/autotrain.py`, không cần cài torch trên VPS.

---

## 0. Chốt trước một câu: VPS Oracle KHÔNG train được

Oracle Always Free **không có GPU**. LoRA (unsloth/bitsandbytes) cần CUDA. Train 3B trên
CPU ARM 4 core = tính bằng **tuần** cho vài nghìn mẫu, và gần như chắc chắn chết vì swap
trước khi xong. Nên đừng cố.

Cách đúng — **chia đôi việc**, VPS làm phần chạy 24/7, GPU chỉ chạy đúng 1 khâu:

| Khâu | Chạy ở đâu | Vì sao |
|------|-----------|--------|
| Gom hội thoại thật từ bot | VPS | đọc sqlite, rẻ, chạy đêm |
| Lọc chất lượng + dedupe + cân ngôn ngữ | VPS | CPU, vài giây |
| Chấm điểm (eval) model đang chạy | VPS | gọi API local |
| Xuất "job" (dataset + script + manifest) | VPS | đóng gói sẵn |
| **Train LoRA** | **máy có GPU** | Kaggle free / Colab / thuê 4090 |
| Nhận GGUF, tạo model Ollama, promote | VPS | `ollama create` chạy CPU được |
| Rollback nếu eval tụt | VPS | tự động |

Nói cách khác: VPS là **nhà máy dữ liệu + phòng kiểm định**, GPU là **cái lò**. VPS bật 24/7
để nuôi dữ liệu, còn lò chỉ chạy 1–2 giờ mỗi lần có job.

---

## 1. Chạy thử 5 phút (không cần GPU, không cần mạng)

```bash
cd /opt/crazytop            # hoặc thư mục project của bạn

.venv/bin/python3 training/autotrain.py selftest     # 31 mục kiểm nội bộ
.venv/bin/python3 training/autotrain.py collect      # đọc data/bot.sqlite3
.venv/bin/python3 training/autotrain.py build        # lọc → training/dataset/{train,val}.jsonl
.venv/bin/python3 training/autotrain.py status       # xem đang ở bước nào
```

`status` sẽ nói thẳng bước tiếp theo là gì. Lúc mới chạy bot, dữ liệu còn ít thì nó sẽ bảo
"chưa đủ mẫu" — đúng, **đừng train dưới 300 mẫu**.

Bộ đề chấm điểm: `training/golden_set.jsonl` (19 đề, phủ 8 loại việc × vi/en/zh).
Muốn thêm đề thì thêm 1 dòng JSON, không sửa code.

---

## 2. Từng bước làm gì (và lọc cái gì)

### `collect` — gom từ hội thoại thật
Đọc `messages` trong `data/bot.sqlite3` (chỉ `scope='chat'`), ghép cặp user→assistant.

Tự động **loại**:
- câu trả lời quá ngắn (< 60 ký tự) hoặc quá dài (> 9000)
- mẫu còn placeholder `[CẦN ĐIỀN]`, `TODO`
- mở bài rác kiểu "Dưới đây là…", "Chắc chắn rồi…"
- trả lời lặp từ (copy-paste, 4-gram trùng > 30%)
- **sai ngôn ngữ** (hỏi tiếng Việt mà trả lời tiếng Anh)
- **cặp bị người dùng chửi nhẹ ngay sau đó**: nếu tin tiếp theo của user là
  "sai rồi / không đúng / làm lại / dở quá / wrong" → cặp đó bị loại. Đây là tín hiệu
  chất lượng miễn phí, không cần chấm điểm bằng model.
- trùng gần (simhash 64-bit, hamming ≤ 3): cùng câu hỏi chỉ giữ 1 bản.

### `build` — biến thành dataset đúng template
Gộp 3 nguồn: `training/dataset/raw_pairs.jsonl` (hội thoại) + `training/inbox/*.jsonl`
(mẫu bạn tự thêm) + `training/sft.jsonl` (nếu `gen_sft.py` đã sinh).

- Mỗi mẫu dùng **đúng Ring 0** trong `core/system_prompt.txt` (+ khoá ngôn ngữ như lúc chạy).
  Template train = template chạy, đây là lý do không bị "ngơ" lúc inference.
- Cân ngôn ngữ, 2 chế độ:
  · **mặc định**: chỉ cắt khi một ngôn ngữ chiếm quá **80%** (`--max-share 0.8`) — giữ được
    gần hết dữ liệu quý, vẫn tránh "chỉ có 1 ngôn ngữ".
  · **`--balance-strict`**: ép đúng **60/40** như HANDOFF 12.4. Dataset sẽ nhỏ đi, nhỏ bằng
    mức ngôn ngữ hiếm nhất cho phép. Dùng khi bạn thấy model bị lệch ngôn ngữ.
  Không chế độ nào bịa thêm mẫu.
- Tách train/val 95/5, dedupe chéo để val không trùng train.
- Ra `training/dataset/report.json`: số mẫu, tỉ lệ ngôn ngữ, phân bố việc, **lý do loại**.

Muốn thêm mẫu tay: bỏ file `training/inbox/ten.jsonl`, mỗi dòng
`{"user": "...", "assistant": "..."}` — lần `build` sau tự nhận.

### `eval` — chấm điểm thật, không phải cảm giác
Chạy 19 đề qua API (`POST /chat`) và chấm **máy chấm được**:
có đủ khối bắt buộc (HOOK/THÂN/CTA/LỜI/HÌNH/…), đúng ngôn ngữ, đủ/không quá số từ,
có số liệu, không mở bài rác, số hashtag trong mức.

```bash
.venv/bin/python3 training/autotrain.py eval --model qwen2.5:3b        # lấy baseline
.venv/bin/python3 training/autotrain.py eval --model crazytop-lora:3b  # so với baseline
```

Điểm lưu ở `training/state/eval-*.json` + baseline trong `state.json`.
`--strict` trả mã 4 nếu tụt quá `--threshold` (mặc định 3 điểm) → dùng được trong CI/cron.

### `job` — đóng gói cho máy GPU
```bash
.venv/bin/python3 training/autotrain.py job            # cần >= 300 mẫu
```
Ra `training/jobs/<ts>/`:
`train.jsonl`, `val.jsonl`, `train_gpu.py`, `Modelfile.lora`, `manifest.json`, `README.txt`, `job.zip`.

`manifest.json` ghim **sha256 của từng file** và **sha256 của Ring 0** — để sau này biết
"bản LoRA này train trên prompt nào". Đổi Ring 0 sau khi train = lệch template, phải train lại.

### `train` — chỉ chạy ở máy có GPU
```bash
python3 training/autotrain.py train --job training/jobs/<ts>
```
Trên VPS nó **từ chối** (mã thoát 5) và chỉ đúng file cần mang đi. Trên máy GPU nó chạy
`train_gpu.py` (unsloth 4-bit, r=16, alpha=32, 2 epoch, lr 2e-4, max_seq 4096) rồi xuất GGUF q4_k_m.

Ba lựa chọn GPU thực tế:

| Nơi | Giá | Thời gian cho ~3k mẫu, 3B | Ghi chú |
|-----|-----|---------------------------|---------|
| Kaggle Notebook | free (2×T4, 30h/tuần) | 1,5–2,5h | đủ dùng, phải upload file bằng tay |
| Google Colab free | free (T4, giới hạn giờ) | 2–3h | dễ bị ngắt phiên |
| Thuê 4090 | ~0,4$/h | ~1–1,5h | ổn định nhất, tốn ~0,5$ mỗi lần train |

### `promote` — đưa lên, có kiểm định và tự lùi
```bash
.venv/bin/python3 training/autotrain.py promote --gguf out/gguf/model.gguf --model crazytop-lora:3b
# xem kế hoạch trước (mặc định chỉ in, không đổi gì)
.venv/bin/python3 training/autotrain.py promote ... --yes   # chạy thật
```
Trình tự: `ollama create` → backup `.env` (`.env.bak-<ts>`, quyền 600) → đổi
`MODEL_SMALL/MODEL_BIG` → restart `crazytop` + `crazytop-bot` → chờ `/health` → **eval** →
nếu health lỗi hoặc eval tụt quá ngưỡng: **khôi phục `.env` cũ + restart lại** và báo ROLLBACK.

Không bao giờ chạm `data/`: điểm và hội thoại của người dùng giữ nguyên.

### `loop` — cái chạy 24/7
```bash
.venv/bin/python3 training/autotrain.py loop --notify
```
`collect → build → (đủ mẫu & chưa có job treo & có thêm ≥100 mẫu mới) → job → nhắn admin`.
Job mới để trạng thái "chờ nhận"; khi bạn `promote` xong nó tự xoá trạng thái treo.

---

## 3. Bật chạy tự động trên VPS

```bash
sudo bash deploy/install-autotrain.sh          # mặc định /opt/crazytop
```
Cài 2 timer:
- **03:30 mỗi đêm**: `loop` (gom + lọc + xuất job nếu đủ) — có `flock`, không chạy chồng
- **05:00 thứ 2**: `eval` (đo drift model đang chạy)

Kiểm tra:
```bash
systemctl list-timers | grep autotrain
journalctl -u autotrain -n 50
.venv/bin/python3 training/autotrain.py status
```

---

## 4. Luật chất lượng (đừng phá)

| Luật | Vì sao |
|------|--------|
| < 300 mẫu thì **không** train | học thuộc, hỏng khả năng nói chung |
| 2–3 epoch, không hơn | 5 epoch = trả lời câu nào cũng như quảng cáo |
| Đóng băng Ring 0 trong lúc train | đổi prompt sau train = LoRA lệch |
| Giữ 60/40 vi/en (hoặc tối thiểu đừng để 1 ngôn ngữ > 80%) | 100% một ngôn ngữ → lệch ngôn ngữ lúc chạy |
| Muốn nó **biết thêm dữ kiện** → Ring 3 (memory), không phải train | train không dạy được dữ kiện mới |
| Muốn nó **làm được việc mới** → viết skill `.md`, không phải train | nhanh hơn, không rủi ro |
| Chỉ train khi **đúng nội dung nhưng sai giọng / sai format** | HANDOFF 12.2 |

---

## 5. Lỗi hay gặp

| Hiện tượng | Nguyên nhân | Xử lý |
|-----------|-------------|-------|
| `collect` ra 0 mẫu | bot chưa có hội thoại `scope='chat'`, hoặc DB ở path khác | `--db /duong/dan/bot.sqlite3` |
| `build` loại gần hết | trả lời của bot quá ngắn / mở bài rác | xem `report.json` → sửa prompt hoặc skill |
| `job` bảo chưa đủ mẫu | < 300 mẫu | viết thêm skill, chạy bot thêm; `--force` nếu bạn chấp nhận rủi ro |
| `train` mã 5 | máy không có CUDA | mang job sang Kaggle/Colab/4090 |
| `ollama create` lỗi | thiếu file hoặc sai đường dẫn trong Modelfile | để `model.gguf` cùng thư mục Modelfile |
| promote xong eval tụt | data ít/rác, hoặc Ring 0 đã đổi sau train | nó tự rollback; xem `training/state/eval-*.json` mục `items` |
| `loop` không tạo job mới | còn job treo chưa promote | `promote` hoặc xoá `outstanding_job` trong `training/state/state.json` |

---

## 6. File nào sinh ra (đều nằm trong .gitignore)

```
training/dataset/     raw_pairs.jsonl, train.jsonl, val.jsonl, report.json
training/jobs/<ts>/   job train đóng gói sẵn
training/state/       state.json, eval-*.json, loop-*.json
training/inbox/       mẫu bạn tự thêm
```
