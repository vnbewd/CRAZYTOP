# HANDOFF — DỰ ÁN CRAZYTOP (Cập nhật: 16/12/2026)

## 0. Vị trí file HANDOFF, kết nối & đường dẫn cố định (tự động áp dụng, không hỏi lại)
- **Vị trí file HANDOFF cố định trên PC Windows:** `D:\CRAZYTOP\HANDOFF.md`
  - Lệnh đẩy `HANDOFF.md` từ PowerShell PC lên VPS:
    `scp -i "D:\ssh\ssh-key-2026-12-15.key" "D:\CRAZYTOP\HANDOFF.md" ubuntu@64.110.74.150:/tmp/HANDOFF.md`
- **VPS:** `64.110.74.150` | **SSH User:** `ubuntu` | **SSH Key (PC Windows):** `D:\ssh\ssh-key-2026-12-15.key`
  - Lệnh kết nối SSH từ PowerShell PC:
    `ssh -i "D:\ssh\ssh-key-2026-12-15.key" ubuntu@64.110.74.150`
  - Lệnh đẩy file từ PowerShell PC lên VPS:
    `scp -i "D:\ssh\ssh-key-2026-12-15.key" "<file_tren_D>" ubuntu@64.110.74.150:/tmp/<ten_file>`
- **Service User & Thư mục chính trên VPS:** user `crazytop`, thư mục `/opt/crazytop`, Python venv `/opt/crazytop/.venv/bin/python3`
- **File cấu hình & mã nguồn trọng yếu trên VPS:**
  - Cấu hình môi trường: `/opt/crazytop/.env` (nạp bởi `EnvironmentFile=/opt/crazytop/.env`)
  - System prompt chính: `/opt/crazytop/core/system_prompt.txt` (backup: `/opt/crazytop/core/system_prompt.v2.1.backup.txt`, `/opt/crazytop/backups/atdh_kit_*/system_prompt.txt.bak`)
  - Kho tài liệu KB/Playbook: `/opt/crazytop/knowledge/02-knowledge-base.md`, `/opt/crazytop/knowledge/04-playbook.md`
  - Dữ liệu inbox autotrain: `/opt/crazytop/training/inbox/atdh_kit_30.jsonl`, `/opt/crazytop/training/inbox/atdh_kit_more.jsonl`
  - API Server (FastAPI, port `127.0.0.1:8100`): `/opt/crazytop/app/server.py` (backup: `/opt/crazytop/app/server.py.bak.paged`, `/opt/crazytop/app/server.py.bak.ping`, `/opt/crazytop/app/server.py.bak.092402`)
  - Đọc dài chia phần: `/opt/crazytop/app/paged_reader.py`
  - Systemd services: `crazytop.service`, `crazytop-bot.service`
  - Systemd timers: `autotrain.timer`, `autotrain-eval.timer`
- **Các file/thư mục liên quan trên PC Windows:**
  - File Handoff: `D:\CRAZYTOP\HANDOFF.md`
  - Thư mục project trên ổ D: `D:\CRAZYTOP` (gồm `training`, `.env`, `chat.py`, `crazytop_config.json`, `HANDOFF.md`, `nap.py`, `requirements.txt`...)
  - Bộ kit ATDH: `D:\ATDH-AI-TRAINING` (`01-system-prompt.md`, `02-knowledge-base.md`, `03-finetune.jsonl`, `04-playbook.md`, `05-agent-mau.py`, `00-README-VI.md`)
  - File patch server/paged_reader: `D:\server_paged_reader_patch_script.txt` -> `/tmp/patch_server.py`

## 1. Việc đã làm trong phiên 16/12/2026
- **Nạp Knowledge Base, Playbook & quy tắc từ bộ `ATDH-AI-TRAINING`:**
  - Đưa `02-knowledge-base.md` và `04-playbook.md` vào `/opt/crazytop/knowledge/` (owner `crazytop:crazytop`) và bổ sung khối quy tắc khảo sát/phân tích bản quyền/patch vào `/opt/crazytop/core/system_prompt.txt` (có backup trước khi sửa).
  - Khởi động lại `crazytop.service` và `crazytop-bot.service` (cả hai đang chạy `active`).
- **Chuẩn hóa dataset & chạy pipeline `autotrain`:**
  - Chuyển đổi 30 mẫu từ `03-finetune.jsonl` sang `training/inbox/atdh_kit_30.jsonl` và bổ sung 8 mẫu chi tiết vào `training/inbox/atdh_kit_more.jsonl`.
  - Chạy `collect` (`mới 11 · tổng 19 · loại 13`) và `build` (`train 4 · val 1 · ngôn ngữ {'en': 1, 'vi': 4}`) qua `/opt/crazytop/.venv/bin/python3` từ `/opt/crazytop`; trạng thái hiện tại vẫn là `sẵn sàng train: CHƯA (cần 300+ mẫu train)`.
- **