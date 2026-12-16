# HANDOFF — DỰ ÁN CRAZYTOP (Cập nhật: 15/12/2026)

## 1. Trạng thái hiện tại
- **VPS Production (`64.110.74.150`, user `crazytop`, thư mục `/opt/crazytop`):**
  - Đã nâng cấp **CRAZYTOP** lên **Prompt Pack v2.2** (`core/system_prompt.txt`, sao lưu v2.1 tại `core/system_prompt.v2.1.backup.txt`, nạp các skill `.md` và `training/SFT_TASK_BANK.md`).
  - Đã cài bổ sung `httpx`, `fastapi`, `pyTelegramBotAPI` trong `/opt/crazytop/.venv` và chạy thông bộ test hiện có.
- **Pipeline Autotrain (`crazytop-autotrain`):**
  - Đã cài đặt đầy đủ vào `/opt/crazytop` (`training/autotrain.py`, `training/golden_set.jsonl`, `training/AUTOTRAIN.md`, `tests/test_autotrain.py`, `tests/run_all.sh`, `deploy/*.service`, `deploy/*.timer`, `deploy/install-autotrain.sh`).
  - Đã bật 2 systemd timer: `autotrain.timer` (`03:30 UTC` mỗi đêm: `collect -> build` và xuất job nếu đủ điều kiện) và `autotrain-eval.timer` (`05:00 UTC` thứ Hai: chấm điểm `eval`).
  - Kết quả kiểm tra thực tế: `selftest` đạt **33/33 pass**; `loop` và `build` chạy sạch (`0` mẫu bị loại), thu được **4 mẫu train + 1 mẫu val** (`vi: 4`, `en: 1`; các task `other`, `qa_summary`, `research_brief`, `video_script`). Chưa đủ ngưỡng tối thiểu **300 mẫu train** để xuất job train.
  - VPS không có GPU: khi đủ mẫu và có job trong `training/jobs/<ts>/`, sẽ mang job sang máy có GPU (Kaggle/Colab/thuê GPU) chạy fine-tune rồi mới đưa model `.gguf` về `promote`.
- **Git & GitHub (`https://github.com/vnbewd/CRAZYTOP.git`):**
  - Đã khởi tạo repo tại `/opt/crazytop` (nhánh `main`), cấu hình `credential.helper store` cho user `crazytop` và đẩy các bản cập nhật lên GitHub.
  - Đã chặn `.env`, `.git-credentials`, `.gitconfig`, `.venv/` và dữ liệu/model nặng trong `.gitignore`.

## 2. Quy tắc vận hành bắt buộc
- **Không dùng `git add .`:** Luôn `git add` tường minh từng thư mục/file và kiểm tra `git status` trước khi `commit` để tránh lọt token hoặc file cấu hình nhạy cảm.
- **Chạy Python/Autotrain trên VPS:** Luôn gọi qua `/opt/crazytop/.venv/bin/python3` từ `/opt/crazytop` (không gõ thẳng `autotrain.py`).
- **Đồng bộ Handoff:** Giữ `HANDOFF.md` là file độc lập trên Google Drive và đồng bộ bản cập nhật lên GitHub sau các mốc quan trọng.

## 3. Việc cần làm tiếp theo
1. Tích lũy thêm hội thoại thật từ bot/chat hoặc thêm mẫu chuẩn dạng `{"user": "...", "assistant": "..."}` vào `training/inbox/*.jsonl` để tăng số mẫu (mục tiêu ≥ 300 mẫu train), đồng thời viết thêm skill `.md` cho các tác vụ mới.
2. Chạy `eval` lấy điểm baseline cho model hiện tại khi dịch vụ API đang hoạt động.
3. Kiểm thử phản hồi thực tế trên `chat.py` (máy Windows) với các câu hỏi dễ bịa số liệu/thời gian thực để xác nhận hành vi của Ring 0 v2.2.
# HANDOFF — DỰ ÁN CRAZYTOP (Cập nhật: 16/12/2026)

## 0. Thông tin kết nối & đường dẫn cố định (tự động áp dụng, không hỏi lại)
- **VPS:** `64.110.74.150` | **SSH User:** `ubuntu` | **SSH Key (PC Windows):** `D:\ssh\ssh-key-2026-12-15.key`
  - Lệnh kết nối SSH từ PowerShell PC:
    `ssh -i "D:\ssh\ssh-key-2026-12-15.key" ubuntu@64.110.74.150`
  - Lệnh đẩy file từ PowerShell PC lên VPS:
    `scp -i "D:\ssh\ssh-key-2026-12-15.key" "<file_tren_D>" ubuntu@64.110.74.150:/tmp/<ten_file>`
- **Service User & Thư mục chính trên VPS:** user `crazytop`, thư mục `/opt/crazytop`, Python venv `/opt/crazytop/.venv/bin/python3`
- **File cấu hình & mã nguồn trọng yếu:**
  - Cấu hình môi trường: `/opt/crazytop/.env` (nạp bởi `EnvironmentFile=/opt/crazytop/.env`)
  - API Server (FastAPI, port `127.0.0.1:8100`): `/opt/crazytop/app/server.py` (bản sao lưu: `/opt/crazytop/app/server.py.bak.paged`, `/opt/crazytop/app/server.py.bak.ping`)
  - Đọc dài chia phần: `/opt/crazytop/app/paged_reader.py`
  - Log thư mục: `/opt/crazytop/logs` (hiện trống; log chính ghi qua `systemd` journal)
  - Systemd services: `crazytop.service`, `crazytop-bot.service`
- **File patch đã dùng trên PC:** `D:\server_paged_reader_patch_script.txt` -> đẩy lên VPS tại `/tmp/patch_server.py`

## 1. Việc đã làm trong phiên hôm nay (16/12/2026)
- **Triển khai & vá `paged_reader` + `server.py`:**
  - Chuyển `D:\server_paged_reader_patch_script.txt` lên VPS `/tmp/patch_server.py` qua `scp` (sau khi sửa lỗi chạy nhầm `scp` bên trong shell Linux).
  - Chạy `/tmp/patch_server.py` với `PYTHONPATH=/opt/crazytop` bằng `/opt/crazytop/.venv/bin/python3`, biên dịch sạch (`py_compile`) `paged_reader.py` và `server.py`, khởi động lại `crazytop.service` và `crazytop-bot.service` (cả hai `active`).
  - Xác nhận `paged_reader.split_into_parts`: không chia khi `<= 4500` ký tự, dùng `chunk_size = 2500` cho `4501–10000` ký tự, và chia ~10 phần khi `> 10000` ký tự.
- **Giảm độ trễ trên VPS CPU-only (8GB RAM):**
  - Cập nhật `NUM_CTX=2048` và `FILE_NUM_CTX=2048` vào `/opt/crazytop/.env` (trước đó mặc định `NUM_CTX=4096`, `FILE_NUM_CTX=8192`).
  - Thêm bản vá phản hồi tức thì (`fast_ping`) ngay đầu `POST /chat` trong `/opt/crazytop/app/server.py` để trả lời `ping` / `/ping` ngay không qua Ollama, kèm backup `/opt/crazytop/app/server.py.bak.ping`.
  - Xác nhận nguyên nhân trễ cao trước đó là do `llama-server` chạy CPU nặng và `ping` phải xếp hàng qua `/chat` -> Ollama.

## 2. Trạng thái kế thừa từ bản trước (15/12/2026)
- **CRAZYTOP Prompt Pack v2.2** trên `/opt/crazytop` (`core/system_prompt.txt`, backup `core/system_prompt.v2.1.backup.txt`, nạp các skill `.md` và `training/SFT_TASK_BANK.md`).
- **Pipeline Autotrain (`crazytop-autotrain`):** đã cài đặt tại `/opt/crazytop`, bật `autotrain.timer` (`03:30 UTC` hằng đêm) và `autotrain-eval.timer` (`05:00 UTC` thứ Hai); `selftest` đạt `33/33 pass`, hiện mới có `4` mẫu train + `1` mẫu val (chưa đủ ngưỡng xuất job `300` mẫu train); fine-tune thực hiện ngoài VPS có GPU rồi đưa `.gguf` về `promote`.
- **Git & GitHub (`https://github.com/vnbewd/CRAZYTOP.git`):** nhánh `main` tại `/opt/crazytop`, có `.gitignore` chặn `.env`, `.git-credentials`, `.gitconfig`, `.venv/`, dữ liệu/model nặng.

## 3. Quy tắc vận hành bắt buộc
- **Luôn nhớ & tự điền đủ thông tin kết nối/đường dẫn:** VPS `64.110.74.150`, SSH user `ubuntu`, key `D:\ssh\ssh-key-2026-12-15.key`, service user `crazytop`, thư mục `/opt/crazytop`, venv `/opt/crazytop/.venv/bin/python3`, `.env` tại `/opt/crazytop/.env`. Xuất lệnh hoàn chỉnh, tự điền sẵn đường dẫn/tham số cho người dùng chạy trực tiếp trên PC/VPS.
- **Không dùng `git add .`:** Luôn `git add` từng file/thư mục cụ thể và kiểm tra `git status` trước khi `commit`.
- **Chạy Python trên VPS:** Luôn gọi `/opt/crazytop/.venv/bin/python3` (và `PYTHONPATH=/opt/crazytop` khi chạy script ngoài `/opt/crazytop/app`).
- **Đồng bộ Handoff:** Giữ `HANDOFF.md` / `HANDOFF.txt` là file độc lập trên Google Drive và đồng bộ lên GitHub sau các mốc quan trọng.

## 4. Việc cần làm tiếp theo
1. Kiểm tra thực tế sau restart & vá `fast_ping` trên PC (Telegram desktop) với `ping` và một nội dung/link dài `> 4500` ký tự + lệnh `tiếp`.
2. Đánh giá hiệu năng thực tế của `NUM_CTX=2048` / `FILE_NUM_CTX=2048` trên CPU 8GB RAM và tinh chỉnh `split_into_parts` nếu cần chia nhỏ sớm hơn.
3. Tích lũy thêm dữ liệu hội thoại vào `training/inbox/*.jsonl` (mục tiêu `>= 300` mẫu train), chạy `eval` baseline khi API đang chạy, và kiểm thử hành vi Ring 0 v2.2 trên `chat.py` (PC Windows).