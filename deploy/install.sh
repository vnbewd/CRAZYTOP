#!/usr/bin/env bash
# ============================================================================
# CRAZYTOP Tier 1 — cài đặt trên VPS (Ubuntu 22.04 / 24.04, ARM hoặc x86)
#
# Cách dùng (chạy từ thư mục pack đã upload lên VPS):
#   chmod +x deploy/install.sh
#   sudo bash deploy/install.sh
#
# Script KHÔNG tự điền token, KHÔNG tự chạy bot. Nó cài xong phần cứng thì
# dừng lại để bạn sửa .env — đó là chỗ duy nhất bạn phải tự làm.
# Chạy lại nhiều lần được (idempotent), không xoá dữ liệu trong data/.
# ============================================================================
set -euo pipefail

APP_DIR="/opt/crazytop"
APP_USER="crazytop"
PY_BIN="${PY_BIN:-python3}"

say() { printf "\n\033[1;36m[%s] %s\033[0m\n" "$(date +%H:%M:%S)" "$*"; }
warn() { printf "\n\033[1;33m[!] %s\033[0m\n" "$*"; }

[[ $EUID -eq 0 ]] || { echo "Cần chạy bằng sudo/root."; exit 1; }

# ---------------------------------------------------------------- 1. gói hệ thống
say "Cài gói hệ thống (python, venv, unrar, 7z, ffmpeg, sqlite)"
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq \
  python3 python3-venv python3-pip \
  unrar-free p7zip-full ffmpeg sqlite3 curl ca-certificates \
  >/dev/null

# rarfile gọi binary "unrar" hoặc "unar"; Ubuntu mới có unar
if ! command -v unrar >/dev/null 2>&1 && ! command -v unar >/dev/null 2>&1; then
  apt-get install -y -qq unar >/dev/null || warn "Không cài được unrar/unar — RAR sẽ không giải nén được (ZIP/7z vẫn OK)."
fi

# ---------------------------------------------------------------- 2. user + thư mục
if ! id "$APP_USER" >/dev/null 2>&1; then
  say "Tạo user hệ thống $APP_USER"
  adduser --system --group --home "$APP_DIR" --shell /usr/sbin/nologin "$APP_USER"
fi

say "Tạo cấu trúc thư mục trong $APP_DIR"
mkdir -p "$APP_DIR"/{data,logs,secrets,core,skills,bot/locales,app,deploy,training}
chown -R "$APP_USER:$APP_USER" "$APP_DIR"
chmod 700 "$APP_DIR/secrets"

# ---------------------------------------------------------------- 3. swap
RAM_MB=$(awk '/MemTotal/{printf "%d", $2/1024}' /proc/meminfo)
if [[ "$RAM_MB" -lt 9000 && ! -f /swapfile ]]; then
  warn "RAM ${RAM_MB}MB — tạo swap 4GB để 7b không bị OOM kill"
  fallocate -l 4G /swapfile || dd if=/dev/zero of=/swapfile bs=1M count=4096
  chmod 600 /swapfile
  mkswap /swapfile >/dev/null
  swapon /swapfile
  grep -q '^/swapfile' /etc/fstab || echo '/swapfile none swap sw 0 0' >> /etc/fstab
  # Giảm swappiness để ưu tiên RAM, chỉ swap khi thật cần
  sysctl -w vm.swappiness=10 >/dev/null
  grep -q '^vm.swappiness' /etc/sysctl.conf || echo 'vm.swappiness=10' >> /etc/sysctl.conf
fi

# ---------------------------------------------------------------- 4. python venv
if [[ ! -x "$APP_DIR/.venv/bin/python3" ]]; then
  say "Tạo venv"
  "$PY_BIN" -m venv "$APP_DIR/.venv"
fi
say "Cài Python dependencies"
"$APP_DIR/.venv/bin/pip" install -q -U pip wheel
"$APP_DIR/.venv/bin/pip" install -q -r "$APP_DIR/requirements.txt"

# ---------------------------------------------------------------- 5. ollama
if ! command -v ollama >/dev/null 2>&1; then
  say "Cài Ollama"
  curl -fsSL https://ollama.com/install.sh | sh
else
  say "Ollama đã có — bỏ qua"
fi
systemctl enable --now ollama 2>/dev/null || true

say "Pull model (3b luôn cần; 7b chỉ khi RAM >= 16GB)"
ollama pull qwen2.5:3b || warn "Pull 3b lỗi — kiểm tra mạng rồi chạy: ollama pull qwen2.5:3b"
if [[ "$RAM_MB" -ge 15000 ]]; then
  ollama pull qwen2.5:7b || warn "Pull 7b lỗi — 3b vẫn chạy được, chỉ yếu hơn khi suy luận."
else
  warn "RAM ${RAM_MB}MB < 16GB → KHÔNG pull 7b. Sửa .env: MODEL_BIG=qwen2.5:3b"
fi

# ---------------------------------------------------------------- 6. .env
if [[ ! -f "$APP_DIR/.env" ]]; then
  if [[ -f "$APP_DIR/.env.example" ]]; then
    cp "$APP_DIR/.env.example" "$APP_DIR/.env"
  else
    warn "Thiếu .env.example — tạo .env tối thiểu, nhớ điền các mục còn lại."
    printf 'BOT_TOKEN=\nADMIN_CHAT_ID=0\nAI_URL=http://127.0.0.1:8100\nCRAZYTOP_TOKEN=\n' > "$APP_DIR/.env"
  fi
  chmod 600 "$APP_DIR/.env"
  chown "$APP_USER:$APP_USER" "$APP_DIR/.env"
  TOKEN=$(python3 -c "import secrets;print(secrets.token_urlsafe(32))")
  sed -i "s|^CRAZYTOP_TOKEN=.*|CRAZYTOP_TOKEN=${TOKEN}|" "$APP_DIR/.env"
  warn ".env đã tạo (quyền 600), CRAZYTOP_TOKEN đã sinh tự động."
else
  say ".env đã có — giữ nguyên, không ghi đè"
fi

# ---------------------------------------------------------------- 7. service
say "Cài systemd units"
for unit in crazytop.service crazytop-bot.service; do
  if [[ -f "$APP_DIR/deploy/$unit" ]]; then
    cp "$APP_DIR/deploy/$unit" /etc/systemd/system/
  fi
done
systemctl daemon-reload
chown -R "$APP_USER:$APP_USER" "$APP_DIR"

# ---------------------------------------------------------------- 8. nhắc việc còn lại
cat <<EOF

============================================================================
CÀI XONG PHẦN HỆ THỐNG. Còn 3 việc bạn phải tự làm (5 phút):

1) Điền token bot vào .env:
     sudo nano $APP_DIR/.env
   → BOT_TOKEN=...        (lấy ở @BotFather)
   → ADMIN_CHAT_ID=...    (lấy ở @userinfobot)
   (CRAZYTOP_TOKEN đã tự sinh, không cần đụng)

2) Bật API server trước, đợi nó khoẻ:
     sudo systemctl enable --now crazytop
     curl -s localhost:8100/health
   Thấy {"ok":true,...} là được.

3) Bật bot:
     sudo systemctl enable --now crazytop-bot
     sudo journalctl -u crazytop-bot -f     # xem log, Ctrl+C để thoát

Kiểm tra nhanh:
     systemctl status crazytop crazytop-bot --no-pager
     curl -s localhost:8100/skills | head -c 400

Mở port ra ngoài thì đọc mục 7 trong HANDOFF (phải mở CẢ Security List
trên web Oracle VÀ iptables/ufw trong máy — quên cái thứ 2 là không vào được).
============================================================================
EOF
