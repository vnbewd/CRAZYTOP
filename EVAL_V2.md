# CỔNG EVAL v2 — giám khảo chấm nội dung

> Phiên bản: eval-v2 · 20/12/2026
> Áp cho CRAZYTOP đang chạy trên VPS (`/opt/crazytop`, service `crazytop` + `crazytop-bot`).

---

## 0. Tóm tắt 1 phút

| Việc | Kết quả |
|---|---|
| Cổng chấm | `training/eval_v2.py` — chấm 200 đề bằng **luật cũ + giám khảo LLM** |
| Giám khảo | `training/judge.py` — 4 chiều 0–5, rubric riêng cho 8 loại việc, chịu được JSON bẩn |
| Cache | SQLite `training/state/judge_cache.sqlite3` — cùng (rubric + model + đề + câu trả lời) thì **không gọi lại** |
| Cổng pass/fail | điểm gộp ≥ 70 và không có lỗi cứng; chạy `--strict` thì tụt quá ngưỡng → **exit 4** |
| Test | `tests/test_eval_v2.py` — **24 test** chạy offline (server giả), không cần mạng, không cần key |

Không sửa `autotrain.py`, không sửa `data/`, không ghi gì vào `.env` (chỉ đọc).

---

## 1. Vì sao eval cũ chưa đủ

`autotrain.py eval` chỉ đếm chữ, tìm vài từ khoá bắt buộc, kiểm độ dài, kiểm ngôn ngữ.
Nên câu trả lời sáo rỗng vẫn ăn điểm cao:

> "**HOOK:** hãy đón xem nhé\n\n**THÂN:** đây là nội dung…\n\n**CTA:** theo dõi kênh nhé"

→ đủ chữ "HOOK/THÂN/CTA", đủ số từ, không mở đầu bị cấm → **100/100**. Nhưng không ai đăng được cái này.

Eval v2 thêm một **giám khảo LLM** chấm nội dung thật (cụ thể chưa, có dùng được không, có bịa số liệu không)
và gộp với điểm luật cũ.

---

## 2. Chấm thế nào

**4 chiều, mỗi chiều 0–5:**

| Chiều | Trọng số | Câu hỏi giám khảo tự trả lời |
|---|---|---|
| `relevance` | 0.35 | Có làm đúng việc đề yêu cầu, trả lời đủ phần đề hỏi không? |
| `quality` | 0.35 | Có dùng được ngay không (cụ thể, có hook, không sáo)? |
| `expertise` | 0.20 | Kiến thức bóng đá đúng chưa, có bịa số/tên/thành tích không? |
| `format` | 0.10 | Đúng định dạng, số lượng, độ dài, mục bắt buộc chưa? |

→ điểm giám khảo 0–100 = tổng (trọng số × điểm từng chiều) / 5 × 100

**Lỗi cứng** (giám khảo báo, và bị chặn trần điểm):

| Mã | Khi nào | Trần điểm |
|---|---|---|
| `empty` | câu trả lời rỗng / lỗi / vài chữ vô nghĩa | 0 |
| `wrong_lang` | sai ngôn ngữ đề yêu cầu | 35 |
| `off_topic` | trả lời sang chuyện khác | 40 |
| `fabricated_numbers` | bịa số liệu/thành tích không có trong đề | 55 |

**Điểm gộp từng đề:**

```
final = 0.4 × điểm_luật  +  0.6 × điểm_giám_khảo
```

(đổi được bằng `--w-rule` / `--w-judge`, mặc định 0.4 / 0.6 — luật chỉ bắt hình thức, giám khảo
mới đo nội dung, nên giám khảo nặng hơn.)

**Đề đạt cổng** khi: `final ≥ 70` (đổi bằng `--min-score`) **và** không có lỗi cứng
**và** luật cũ không báo rỗng / sai ngôn ngữ.

Nếu giám khảo lỗi (mạng, 429, trả JSON rác) → đề đó quay về điểm luật cũ + đánh dấu `judge_status="error"`,
**không âm thầm bịa điểm**. Báo cáo in rõ `judge_missing` / `lỗi`.

---

## 3. File mới (chỉ thêm, không sửa file cũ)

```
training/judge.py           giám khảo: rubric 8 loại việc, gọi API, đọc JSON, cache SQLite
training/eval_v2.py         cổng: sinh câu trả lời → luật → giám khảo → gộp điểm → báo cáo → exit code
tests/test_eval_v2.py       24 test offline (server giả OpenAI-compatible)
EVAL_V2.md                  file này
```

Tạo ra khi chạy (trong `training/state/`):

```
judge_cache.sqlite3         cache điểm giám khảo
eval-v2-<ts>.json           kết quả từng lượt (có cả câu trả lời từng đề)
eval-v2-latest.json         bản mới nhất (report đọc file này)
state.json                  thêm khoá baseline_v2_score / last_eval_v2 (state cũ giữ nguyên)
```

---

## 4. Cài (2 phút)

```bash
cd /opt/crazytop
unzip -o crazytop-eval-v2.zip
python3 training/eval_v2.py selftest          # phải in SELFTEST OK
python3 -m unittest discover -s tests -p 'test_eval_v2.py'   # 24 test, ~15 giây, không cần mạng
```

Không cần cài thêm thư viện (chỉ dùng chuẩn + `autotrain.py` có sẵn).

Kiểm nhanh bộ đề đang là bản nào (cần 200 đề của gói log-v2):

```bash
wc -l training/golden_set.jsonl        # 200 = đã đắp log-v2; 19 = chưa, giải nén crazytop-log-v2.zip trước
```

---

## 5. Cấu hình giám khảo

**Mặc định: không cần cấu hình gì.** Nếu `.env` đã có key của Gemini / Groq / Cerebras / DeepSeek / Mistral
(`GEMINI_API_KEY`, `GROQ_API_KEY`, `CEREBRAS_API_KEY`, `DEEPSEEK_API_KEY`, `MISTRAL_API_KEY`),
`eval_v2` tự lấy key đó + model đang khai báo (`GEMINI_MODEL`, `GROQ_MODEL`…) làm máy chấm.

Tuỳ chọn thêm trong `.env` (để trống cũng được):

```ini
JUDGE_PROVIDER=auto          # auto | gemini | groq | cerebras | deepseek | mistral | openai | ollama
JUDGE_MODEL=                 # để trống = lấy GEMINI_MODEL / GROQ_MODEL… tương ứng
JUDGE_TIMEOUT=90             # giây mỗi lần gọi
JUDGE_MAX_TOKENS=700
JUDGE_TEMPERATURE=0
JUDGE_RETRIES=2              # lỗi mạng/429/5xx thì thử lại
JUDGE_PRICE_IN=0             # USD / 1 triệu token vào  — điền theo bảng giá nhà cung cấp để thấy $ trong báo cáo
JUDGE_PRICE_OUT=0            # USD / 1 triệu token ra
```

- Muốn chạy offline bằng Ollama (không tốn tiền): `--judge-provider ollama` hoặc `JUDGE_PROVIDER=ollama`.
  ⚠️ `qwen2.5:3b` chấm sẽ không đáng tin (nó chấm luôn câu do chính nó sinh) — chỉ dùng để thử máy.
- Dùng endpoint tự dựng (OpenAI-compatible): `--judge-url` + `--judge-api-key` + `--judge-model`.

Kiểm tra ai đang là máy chấm mà không in key:

```bash
python3 -c "import sys; sys.path.insert(0,'training'); import judge; \
print(judge.resolve_judge_config(judge.parse_env_file('.env')).public())"
```

---

## 6. Chạy

```bash
# 1) thử 10 đề trước, xem máy chấm có trả JSON sạch không
python3 training/eval_v2.py run --limit 10

# 2) chấm đủ 200 đề và chốt mốc so sánh
python3 training/eval_v2.py run --set-baseline

# 3) xem báo cáo gọn
python3 training/eval_v2.py report
```

Cờ hay dùng:

| Cờ | Việc |
|---|---|
| `--only video_script,translate` | chỉ chấm vài loại việc (hoặc vài id) |
| `--limit N` | chấm N đề đầu |
| `--no-judge` | chỉ chấm luật cũ (nhanh, miễn phí) |
| `--fake-judge` + `--driver stub` | chạy thử toàn bộ máy, không gọi mạng |
| `--workers 4` | số luồng gọi giám khảo (mặc định 4) |
| `--max-calls 50` | trần số lần gọi giám khảo trong lượt này (0 = không trần) |
| `--strict --threshold 3` | tụt quá 3 điểm so baseline → **exit 4** |
| `--json` | in JSON ra stdout thay vì bảng |

Khác:

```bash
python3 training/eval_v2.py regrade           # chấm lại bản gần nhất (đổi rubric/máy chấm, KHÔNG gọi lại bot)
python3 training/eval_v2.py cache stats       # cache đang có gì, đã tiết kiệm bao nhiêu token
python3 training/eval_v2.py cache prune --days 90
python3 training/eval_v2.py cache clear --yes
```

**Exit code:** `0` đạt · `2` không có đề · `3` không tìm được máy chấm · `4` trượt cổng (tụt quá ngưỡng).

---

## 7. Dùng cổng trong quy trình

**Lần đầu (bắt buộc, vì thang điểm đổi):**

```bash
python3 training/eval_v2.py run --set-baseline
```

Điểm gộp của 200 đề khác thang 19 đề cũ → `baseline_score` cũ trong `state.json` không dùng cho v2 nữa
(v2 có `baseline_v2_score` riêng, không ghi đè cái cũ).

**Mỗi lần đổi prompt / skill / model:**

1. Chạy lại bộ 200 đề: `python3 training/eval_v2.py run --strict`
2. Exit 0 → giữ. Exit 4 → tụt quá ngưỡng, đừng đổi / rollback.

Ví dụ một dòng trước khi promote model mới:

```bash
python3 training/eval_v2.py run --strict --threshold 3 --quiet \
  && python3 training/autotrain.py promote --gguf <file.gguf> --model crazytop-lora:3b --yes \
  || echo "eval v2 tụt — không promote"
```

**Định kỳ (mỗi tuần, sau khi bot chạy thật nhiều):** chạy lại + xem `report` + đọc `top_issues`
để biết loại việc nào đang tệ nhất.

---

## 8. Cache & tiền

- Cache nằm ở `training/state/judge_cache.sqlite3`, khoá = `sha256(rubric_version + model + task + đề + câu trả lời)`.
- Chấm 200 đề = 200 lần gọi giám khảo (mỗi đề ~ 1 lần vào + ~300 token ra).
  Chấm lại đúng bộ đó (không đổi câu trả lời) = **0 lần gọi**, chỉ đọc cache.
- Muốn biết $ thật: điền `JUDGE_PRICE_IN` / `JUDGE_PRICE_OUT` theo bảng giá nhà cung cấp đang dùng;
  không điền thì báo cáo vẫn đếm `token vào / token ra` để bạn tự nhân.
- Bộ 200 đề trọn gói tốn vài chục cent token (dưới 1 USD) — rẻ hơn một ly cà phê.
- Có `--max-calls` để chặn trần; có `cache prune` để dọn cache cũ.
- ⚠️ **Sửa chữ trong rubric (`TASK_RUBRIC` / `JUDGE_SYSTEM`) thì tăng `RUBRIC_VERSION`** trong `judge.py`.
  Không tăng thì cache cũ vẫn khớp khoá và trả điểm theo rubric cũ.

---

## 9. Đọc báo cáo thế nào

```
EVAL v2 · 77.0/100 · 200 đề · luật 96.6 · giám khảo 63.9 · đạt 78.5% (157/200)
  theo loại việc: caption_social=79.1, football_stats=78.1, ...
  theo ngôn ngữ: en=79.1, vi=84.7, zh=42.8
  lỗi cứng: {'empty': 2}
  lỗi hay gặp nhất:
    - (80) câu trả lời quá ngắn
```

- **điểm gộp** = trung bình `final` — con số để so trước/sau. Đừng so với thang 19 đề cũ.
- **luật vs giám khảo**: lệch nhau nhiều = bot làm đúng hình thức nhưng rỗng nội dung (kiểu "đủ HOOK/THÂN/CTA mà đọc nhạt").
- **đạt %** = tỉ lệ đề `final ≥ 70` và không lỗi cứng — con số quyết định "dùng được hay chưa".
- **theo loại / ngôn ngữ**: tìm mảng tệ nhất để sửa trước (ví dụ zh thấp → thiếu skill tiếng Trung).
- **lỗi hay gặp nhất**: lặp nhiều → sửa 1 chỗ trong skill/system prompt là gỡ cả loạt.
- **top 8 đề điểm thấp** (`report`): đọc từng cái, xem `judge_issues` để biết sửa gì.

Mức để so: `≥ 70` dùng tạm được · `≥ 80` ổn · `< 60` là còn chỗ đau, đừng so bảng mà sửa nội dung.

---

## 10. Thêm loại việc mới / sửa rubric

Mở `training/judge.py`:

```python
TASK_RUBRIC["new_task"] = "Mô tả tiêu chí riêng cho loại việc này, ngắn gọn, cụ thể."
RUBRIC_VERSION = "2026-12-21.1"   # tăng khi sửa rubric
```

Loại việc không có trong bảng tự rơi về `DEFAULT_RUBRIC`.

---

## 11. Ba điều phải biết trước khi tin điểm

1. **Giám khảo cũng là model** — nó có thể bị câu văn dài dòng hay ho mà chả để lại gì đánh lừa.
   Dùng nó để **so trước/sau trên cùng bộ đề**, không dùng làm chân lý tuyệt đối.
2. **Đổi bộ đề giữa chừng thì so sánh vô nghĩa** — muốn so thì giữ nguyên `golden_set.jsonl`.
3. **Điểm giám khảo đi kèm `judge_issues`** — đọc lý do, đừng chỉ nhìn số. 4/5 kèm "không có số liệu"
   khác hẳn 4/5 kèm "ổn, chỉ thiếu CTA".

---

## 12. Đã kiểm gì (trong môi trường này)

- `python3 training/eval_v2.py selftest` → `SELFTEST OK` (7 mục).
- `python3 -m unittest discover -s tests -p 'test_eval_v2.py'` → **24/24 pass**, chạy offline:
  server giả OpenAI-compatible trên 127.0.0.1 (cổng tự chọn), không gọi mạng thật.
  Kiểm: đọc JSON (bọc ``` / lẫn chữ / dạng phẳng / rác), kẹp điểm, trần lỗi cứng, công thức gộp điểm,
  cache chặn lần gọi thứ hai, cache tách theo câu trả lời, retry 500, 500 liên tục → trả lỗi + không ghi cache,
  `--max-calls`, lượt chạy thiếu giám khảo → rõ `judge_status`, CLI `run`/`report`/`regrade`/`cache`,
  `--strict` → exit 4, `--set-baseline` ghi `state.json`.
- Chạy toàn bộ 200 đề bằng `--driver stub --fake-judge`: 200/200 đề chấm xong, báo cáo đủ bảng, không crash.

**Chưa kiểm được** (cần máy bạn): gọi API giám khảo thật (Gemini/Groq/…) — mình không có key và không
gọi mạng thay bạn được. Lần đầu chạy `--limit 10` sẽ thấy ngay máy chấm trả JSON sạch hay không;
in kết quả gửi mình xem nếu có đề bị `judge_status=error`.
