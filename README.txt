CRAZYTOP TIER 1 v2.0 — QUICK START
=================================
Đọc HANDOFF_CRAZYTOP_Tier1.txt trước (nhất là mục 0, 10, 14).
File này chỉ để chạy nhanh, không giải thích kiến trúc.

PACK NÀY CÓ GÌ
--------------
core/     Ring 0 (lõi prompt) + Ring 1 (skills registry) + Ring 3 (memory)
skills/   5 skill .md — thả file mới vào là có năng lực mới, không cần train
app/      Ring 2 (9 tool) + API server FastAPI + routing 3b/7b
bot/      Bot Telegram đa ngôn ngữ vi/en/zh (3 tầng menu, 119 key × 3)
deploy/   install.sh + 2 systemd unit + Modelfile
training/ script LoRA (chạy ở máy có GPU, không phải VPS)
tests/    386 mục kiểm — chạy trước khi deploy, không cần mạng/Telegram/Ollama

TEST TRƯỚC KHI DEPLOY (30 giây)
-------------------------------
  bash tests/run_all.sh
  # → "TẤT CẢ ĐỀU QUA — 386 mục kiểm" (mã thoát 0 = được deploy)

CÀI TRÊN VPS — 1 LỆNH
---------------------
  # upload cả thư mục lên VPS rồi:
  cd crazytop-tier1
  sudo bash deploy/install.sh

Script cài hết: python/venv, unrar/7z/ffmpeg, swap, Ollama + qwen2.5:3b,
tạo .env (tự sinh CRAZYTOP_TOKEN), cài 2 systemd unit.
Chạy lại nhiều lần không hỏng, không xoá data/.

SAU ĐÓ 3 VIỆC TAY (5 phút)
--------------------------
1) sudo nano /opt/crazytop/.env
   → BOT_TOKEN=...       (lấy ở @BotFather)
   → ADMIN_CHAT_ID=...   (lấy ở @userinfobot)
   → nếu RAM < 16GB: đặt MODEL_BIG=qwen2.5:3b

2) Bật API server, đợi khoẻ rồi mới bật bot:
   sudo systemctl enable --now crazytop
   curl -s localhost:8100/health        # thấy {"ok":true,...} là được

3) Bật bot:
   sudo systemctl enable --now crazytop-bot
   sudo journalctl -u crazytop-bot -f   # Ctrl+C để thoát

TEST NHANH
----------
  curl -s localhost:8100/skills | head -c 400
  TOKEN=$(grep CRAZYTOP_TOKEN /opt/crazytop/.env | cut -d= -f2)
  curl -s -X POST localhost:8100/chat \
    -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
    -d '{"message":"Viết 3 hook video bóng đá","lang":"vi","user_id":1}'

  # kiểm tra đa ngôn ngữ đủ key
  cd /opt/crazytop
  .venv/bin/python3 -c "import sys;sys.path.insert(0,'.');from bot import i18n;i18n.startup_check()"

THÊM NĂNG LỰC (không cần train, không sửa code)
-----------------------------------------------
  nano /opt/crazytop/skills/ten_moi.md     # front-matter như các file mẫu
  python3 -m core.skills "câu thử"          # xem skill có được chọn không
  # bot đang chạy vẫn nhận ngay (cache theo mtime)

LƯU Ý
------
- .env quyền 600, không commit git, không gửi qua chat.
- TOOL_ALLOW_SHELL=0 mặc định (an toàn). Chỉ bật khi thật cần.
- num_ctx 4096 là cố ý: tăng lên là chậm và dễ swap.
- Sửa core/system_prompt.txt thì bump version ở đầu file.
- Cập nhật code: KHÔNG ghi đè .env và data/*.sqlite3 (mất điểm của user).
