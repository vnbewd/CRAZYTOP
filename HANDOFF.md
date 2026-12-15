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
