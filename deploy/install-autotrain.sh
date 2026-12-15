#!/usr/bin/env bash
# Bật vòng autotrain của CRAZYTOP trên VPS (chỉ cần chạy 1 lần).
#
#   sudo bash deploy/install-autotrain.sh                 # mặc định /opt/crazytop
#   sudo bash deploy/install-autotrain.sh /duong/dan/kho  # nếu cài chỗ khác
#
# Cài gì: 2 systemd timer (đêm: gom dữ liệu + xuất job; tuần: chấm điểm).
# Không cài gì nặng: pipeline chạy bằng CPU, python stdlib, không cần torch.
set -euo pipefail

APP_DIR="${1:-/opt/crazytop}"
HERE="$(cd "$(dirname "$0")" && pwd)"
PY="$APP_DIR/.venv/bin/python3"

[ -d "$APP_DIR" ] || { echo "Không thấy $APP_DIR — sửa đường dẫn rồi chạy lại."; exit 1; }
[ -x "$PY" ] || { echo "Không thấy $PY — cài theo deploy/install.sh trước."; exit 1; }
[ -f "$APP_DIR/training/autotrain.py" ] || { echo "Thiếu training/autotrain.py trong $APP_DIR"; exit 1; }

echo "→ kiểm tra tool chạy được (selftest)"
( cd "$APP_DIR" && "$PY" training/autotrain.py selftest )

echo "→ cài systemd unit (thay đường dẫn thành $APP_DIR)"
for unit in autotrain.service autotrain.timer autotrain-eval.service autotrain-eval.timer; do
  sed "s#/opt/crazytop#$APP_DIR#g" "$HERE/$unit" > "/etc/systemd/system/$unit"
done

systemctl daemon-reload
systemctl enable --now autotrain.timer autotrain-eval.timer

cat <<EOF

Xong. Đang bật:
  · mỗi đêm 03:30  → gom hội thoại, lọc, xuất job (nếu đủ mẫu)
  · mỗi thứ 2 05:00 → chấm điểm model đang chạy

Xem trạng thái:   systemctl list-timers | grep autotrain
Xem log:          journalctl -u autotrain -n 50
Chạy tay 1 vòng:  cd $APP_DIR && $PY training/autotrain.py loop --json
Xem tổng quan:    cd $APP_DIR && $PY training/autotrain.py status

Nhắc: VPS KHÔNG train được (không GPU). Việc của VPS là nuôi dữ liệu + chấm điểm.
Job train nằm ở $APP_DIR/training/jobs/<mới nhất>/ — mang sang máy GPU chạy train_gpu.py.
EOF
