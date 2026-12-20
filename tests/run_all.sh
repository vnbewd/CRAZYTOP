#!/usr/bin/env bash
# Chạy TOÀN BỘ test của CRAZYTOP Tier 1. Không cần mạng, không cần Telegram,
# không cần Ollama (test tự dựng server giả).
#
#   bash tests/run_all.sh
#
# Mã thoát 0 = tất cả qua. Khác 0 = có bài hỏng (xem dòng ❌ ở trên).

set -uo pipefail
cd "$(dirname "$0")/.."

GREEN=$'\033[32m'; RED=$'\033[31m'; BOLD=$'\033[1m'; DIM=$'\033[2m'; NC=$'\033[0m'

# Dùng python có fastapi/uvicorn: ưu tiên .venv của dự án, không thì python3.
PY=""
if [ -n "${CRAZYTOP_PY:-}" ]; then
  PY="$CRAZYTOP_PY"
elif [ -x .venv/bin/python ]; then
  PY=".venv/bin/python"
else
  PY="python3"
fi

TOTAL_PASS=0
TOTAL_FAIL=0
FAILED_SUITES=()

run_suite() {
  local file="$1" label="$2"
  echo
  echo "${BOLD}━━━ ${label} ━━━${NC}"
  local out
  out="$("$PY" "$file" 2>&1)"
  local code=$?
  echo "$out" | grep -E '❌|KẾT QUẢ|Không|Hỏng|Traceback|Error' || true

  local p f
  p="$(echo "$out" | grep -oE 'KẾT QUẢ: [0-9]+/' | grep -oE '[0-9]+' | head -1)"
  f="$(echo "$out" | grep -oE '/[0-9]+ (pass|ĐẠT|ĐAT)' | grep -oE '[0-9]+' | head -1)"
  TOTAL_PASS=$((TOTAL_PASS + ${p:-0}))
  if [ $code -ne 0 ]; then
    TOTAL_FAIL=$((TOTAL_FAIL + 1))
    FAILED_SUITES+=("$label")
    echo "${RED}✗ ${label} THẤT BẠI${NC}"
    echo "$out" | tail -20
  else
    echo "${GREEN}✓ ${label}: ${p:-0}/${f:-0}${NC}"
  fi
}

echo "${BOLD}════════════════════════════════════════════════════════════════${NC}"
echo "${BOLD} CRAZYTOP Tier 1 — chạy toàn bộ test${NC}"
echo "${BOLD}════════════════════════════════════════════════════════════════${NC}"
echo "${DIM} Python: $("$PY" -V 2>&1) ($PY)${NC}"

run_suite "tests/test_all.py"       "1/8  Lõi 4 vòng + i18n + tool an toàn"
run_suite "tests/test_server.py"    "2/8  API server + vòng lặp tool (Ollama giả)"
run_suite "tests/test_bot_flow.py"  "3/8  Bot Telegram — bấm qua từng màn"
run_suite "tests/test_autotrain.py" "4/8  Autotrain — thu thập, lọc, eval, job, promote"
run_suite "tests/test_streaming.py" "5/8  Trả lời chảy — stream token, hiện dần, tách tin"
run_suite "tests/test_policy.py"    "6/8  Phân quyền + chính sách dữ liệu + /teach, /policy, migration"
run_suite "tests/test_export.py"    "7/8  Xuất file .txt — đúng nội dung, không xuất lại lời người dùng"
run_suite "tests/test_alwayson.py"  "8/8  Always-on — hẹn giờ, sự kiện, outbox, nhịp tim"

# dọn thư mục tạm do test sinh ra
find tests -maxdepth 1 -type d -name '_*' -exec rm -rf {} + 2>/dev/null || true

echo
echo "${BOLD}════════════════════════════════════════════════════════════════${NC}"
if [ ${#FAILED_SUITES[@]} -eq 0 ]; then
  echo "${GREEN}${BOLD} TẤT CẢ ĐỀU QUA — ${TOTAL_PASS} mục kiểm${NC}"
  echo "${BOLD}════════════════════════════════════════════════════════════════${NC}"
  exit 0
else
  echo "${RED}${BOLD} CÓ BÀI HỎNG: ${FAILED_SUITES[*]}${NC}"
  echo "${BOLD}════════════════════════════════════════════════════════════════${NC}"
  exit 1
fi
