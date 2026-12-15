# HANDOFF — DỰ ÁN CRAZYTOP (Cập nhật: 15/12/2026)

## 1. Trạng thái hiện tại
- **VPS Production (`64.110.74.150`):** Đã nâng cấp **CRAZYTOP** lên **Prompt Pack v2.2** thành công; dịch vụ `crazytop.service` và `crazytop-bot.service` đang hoạt động ổn định (`active`).
- **Tài nguyên đã cập nhật tại `/opt/crazytop`:**
- `core/system_prompt.txt`: Bản Ring 0 v2.2 (bản cũ v2.1 đã sao lưu tại `core/system_prompt.v2.1.backup.txt`).
- `skills/*.md`: Đã nạp 8 skill mới (`hook_bank.md`, `seo_title_thumb.md`, `match_recap.md`, `comment_reply.md`, `content_calendar.md`, `fact_check.md`, `tts_read.md`, `series_plan.md`) cùng các skill hiện có, phân quyền `crazytop:crazytop` (`644`).
- `training/SFT_TASK_BANK.md`: Đã lưu bộ task mẫu v2.2.
- **Môi trường & Kiểm thử:**
- Đã cài bổ sung `httpx`, `fastapi`, `pyTelegramBotAPI` vào `/opt/crazytop/.venv`.
- Đã chạy thông toàn bộ 3 bài test (`tests/run_all.sh`) bằng `.venv` và xác nhận `core.skills` chọn tối đa 2 skill (`[\x27match_recap\x27, \x27video_script\x27]`).
- **Git & GitHub (`https://github.com/vnbewd/CRAZYTOP.git`):**
- Đã khởi tạo Git tại `/opt/crazytop` (nhánh `main`), cấu hình `credential.helper store` cho user `crazytop`, đẩy toàn bộ mã nguồn + prompt v2.2 lên GitHub.
- Đã cập nhật `.gitignore` để chặn `.env`, `.git-credentials`, `.gitconfig`, `.venv/`, và dữ liệu/model nặng.

## 2. Quy tắc vận hành bắt buộc
- **Không dùng `git add .`:** Luôn add tường minh các thư mục mã nguồn/tài liệu (`core/`, `skills/`, `app/`, `bot/`, `tests/`, `training/SFT_TASK_BANK.md`, `HANDOFF.md`) và kiểm tra `git status` trước khi `commit` để tránh lọt token hoặc biến môi trường.
- **Chạy Python/Test trên VPS:** Luôn dùng `/opt/crazytop/.venv/bin/python3` (không dùng `python3` hệ thống).
- **Đồng bộ Handoff:** Giữ `HANDOFF.md` là file độc lập trên Google Drive và đồng bộ bản mới nhất lên repo GitHub sau mỗi phiên làm việc lớn.

## 3. Việc cần làm tiếp theo
1. Kiểm thử phản hồi thực tế trên `chat.py` (máy Windows) với các câu hỏi dễ bịa số liệu/thời gian thực để kiểm tra khả năng hỏi lại/từ chối bịa của Ring 0 v2.2.
2. Nạp kiến thức/mã nguồn các tool tự động hóa hiện có vào CRAZYTOP qua `nap.py` hoặc thư mục corpus theo nhu cầu sử dụng.
3. Tinh chỉnh `priority` của các skill (ví dụ hạ `match_recap` từ `13` xuống `11` nếu bị kích hoạt quá rộng).
