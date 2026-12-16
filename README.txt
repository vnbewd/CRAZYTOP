CRAZYTOP TIER 1 v2.0 — QUICK START
=================================
Đọc HANDOFF_CRAZYTOP_Tier1.txt trước (nhất là mục 0, 10, 14).
File này chỉ để chạy nhanh, không giải thích kiến trúc.

PACK NÀY CÓ GÌ
--------------
core/     Ring 0 (lõi prompt) + Ring 1 (skills registry) + Ring 3 (memory)
skills/   5 skill .md — thả file mới vào là có năng lực mới, không cần train
app/      Ring 2 (14 tool: web, ảnh, file, GitHub, Drive) + API server FastAPI + routing 3b/7b
bot/      Bot Telegram đa ngôn ngữ vi/en/zh (3 tầng menu, 119 key × 3)
deploy/   install.sh + 2 systemd unit + Modelfile
training/ script LoRA (chạy ở máy có GPU, không phải VPS)
tests/    528 mục kiểm — chạy trước khi deploy, không cần mạng/Telegram/Ollama

TEST TRƯỚC KHI DEPLOY (30 giây)
-------------------------------
  bash tests/run_all.sh
  # → "TẤT CẢ ĐỀU QUA — 528 mục kiểm" (mã thoát 0 = được deploy)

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

XEM ẢNH + ĐỌC FILE NGƯỜI DÙNG GỬI (v2.2)
----------------------------------------
Trước đây gửi ảnh là bot trả lời "không xem được ảnh". Giờ:
  - ảnh        -> model thị giác mô tả / đọc chữ / trả lời câu hỏi (caption cũng được)
  - zip/rar/7z/tar -> liệt kê file bên trong + đọc text các file bên trong
  - docx/xlsx/pptx -> đọc text (không cần thư viện ngoài, dùng stdlib)
  - pdf        -> pypdf, không có thì gọi `pdftotext`
  - txt/md/csv/json/code... -> đọc thẳng
File được tải về data/inbox/<user_id>/ và nhớ 1 giờ, nên hỏi tiếp
("tóm tắt lại đi", "file thứ 2 nói gì") mà không phải gửi lại.

Bật "mắt" cho bot — thêm vào .env (mặc định đã là ollama):
  # cách 1: Ollama trên cùng VPS (miễn phí, cần ~4GB RAM)
  VISION_PROVIDER=ollama
  VISION_MODEL=qwen2.5vl:3b
  VISION_URL=http://127.0.0.1:11434
  # cách 2: API ngoài (nhanh, không tốn RAM, tốn tiền)
  # VISION_PROVIDER=openai     # hoặc gemini
  # VISION_MODEL=gpt-4o-mini   # hoặc gemini-2.0-flash
  # VISION_API_KEY=sk-...

  ollama pull qwen2.5vl:3b            # lần đầu thôi
  systemctl restart crazytop crazytop-bot

  # kiểm tra: phải thấy provider/model/url
  curl -s localhost:8100/vision/status

Nếu CÓ qwen2.5vl:7b (mạnh hơn ở 4GB RAM nếu máy đủ) thì đổi VISION_MODEL=qwen2.5vl:7b.
Không cấu hình gì thì bot vẫn chạy, chỉ là gửi ảnh sẽ báo "chưa xem được, thử lại sau".

Đọc file — các số chỉnh được trong .env:
  FILE_MAX_MB=20           # Telegram cho tối đa 20MB/lần tải
  FILE_CHUNK_CHARS=3500    # mỗi khối khi đọc file dài
  FILE_MAX_CHUNKS=8        # tối đa 8 khối -> file ~28k ký tự
  FILE_TIMEOUT=600
  UPLOAD_TTL_SECONDS=3600  # nhớ file vừa gửi bao lâu

Tool mới cho model (trong ring 2): see_image, read_document
Endpoint mới: POST /vision {path,question,lang} · POST /file {path,question,lang}
              GET /vision/status

LƯU Ý KHI NÂNG CẤP
------------------
  cp -a /opt/crazytop/.env /opt/crazytop/data /root/crazytop-backup-$(date +%F)/
  rsync -a --exclude .env --exclude 'data/*.sqlite3' <thư mục mới>/ /opt/crazytop/
  /opt/crazytop/.venv/bin/pip install -r /opt/crazytop/requirements.txt
  systemctl restart crazytop crazytop-bot
