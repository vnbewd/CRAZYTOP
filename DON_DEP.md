================================================================================
              CRAZYTOP v3.1.1 — DANH SÁCH FILE RÁC NÊN XOÁ
                        Ngày: 19/12/2026
================================================================================
Mình soi trên chính gói CRAZYTOP.zip bạn gửi (1365 file, 108 MB) và trên gói
cập nhật v3.1.1. Dưới đây là rác thật, kèm bằng chứng — không đoán.

Quy tắc mình dùng: chỉ gọi là rác khi (a) máy tự sinh lại được, (b) đã bị tài
liệu mới thay thế, hoặc (c) 0 byte / không ai dùng. Còn nghi ngờ thì GIỮ.

--------------------------------------------------------------------------------
A. RÁC CHẮC CHẮN XOÁ ĐƯỢC (máy sinh lại, xoá không mất gì)
--------------------------------------------------------------------------------
| # | Đường dẫn                          | Dung lượng | Vì sao là rác                    |
|---|------------------------------------|------------|----------------------------------|
| 1 | CRAZYTOP/.cache/  (1113 file pip)  |  48.9 MB   | Cache tải gói của pip. Xoá cái   |
|   |                                    |            | là lần pip cài sau tải lại.      |
|   |                                    |            | .gitignore đã khai báo .cache/   |
|   |                                    |            | nhưng vẫn bị commit nhầm.        |
| 2 | Mọi __pycache__/  (39 thư mục)     |  0.42 MB   | Bytecode Python tự sinh lại.     |
| 3 | Mọi *.pyc / *.pyo                  |  (gộp mục 2)| Bytecode, đã tính chung ở mục 2.|
| 4 | CRAZYTOP/crazytop_ai.db-wal        |   1.8 MB   | WAL chưa checkpoint. Xoá được     |
|   | CRAZYTOP/crazytop_ai.db-shm        |   ~32 KB   | SAU KHI đã dừng tiến trình.      |
|   |                                    |            | Nên làm sạch bằng:               |
|   |                                    |            |   sqlite3 crazytop_ai.db "PRAGMA |
|   |                                    |            |   wal_checkpoint(TRUNCATE);"     |

→ Tổng dọn được khoảng 49 MB mà không mất một dòng code nào.

--------------------------------------------------------------------------------
B. TÀI LIỆU CŨ ĐÃ BỊ BẢN MỚI THAY (xoá sau khi đã đọc/đối chiếu)
--------------------------------------------------------------------------------
| # | File                                | Dung lượng | Thay bằng gì                     |
|---|-------------------------------------|------------|----------------------------------|
| 5 | HANDOFF_CRAZYTOP_Tier1.txt          |  55.9 KB   | HANDOFF.md (bản v3.1.1 này).     |
|   | (bản v2.1, 15/12)                   |            | Bản v2.1 nói về Tier 1 chưa có   |
|   |                                     |            | Brain Router → dễ gây hiểu sai.  |
| 6 | HUONG_DAN_CAP_NHAT.md               |  10.5 KB   | CAP_NHAT_v3.1.md                 |
|   | (hướng dẫn lên v2.3)                |            |                                  |
| 7 | BAO_CAO_DON_DEP.txt                 |  12.5 KB   | Không cần thay — đây là biên bản |
|   | (báo cáo dọn dẹp v3.0)              |            | một lần. Giữ nếu muốn tra "hồi  |
|   |                                     |            | đó xoá gì", không thì xoá.       |
| 8 | core/system_prompt.v2.1.backup.txt  |   7.6 KB   | core/system_prompt.txt (VI hiện  |
| 9 | core/system_prompt.v2.2.backup.txt  |   8.0 KB   | tại) là bản rollback chính thức. |
|   |                                     |            | Không file code nào đọc 2 file    |
|   |                                     |            | backup này (đã grep toàn bộ).    |

⚠️ Đừng xoá core/system_prompt.txt (bản VI) — đó là đường rollback
   CORE_PROMPT_LANG=vi.

--------------------------------------------------------------------------------
C. CẢNH BÁO: 2.bat — KHÔNG phải rác, nhưng đang là BẪY
--------------------------------------------------------------------------------
File CRAZYTOP/2.bat dùng để bật API + bot trên Windows. Trong nhánh :do_bot nó
chạy:

    set "BOT_DB=%TEMP%\bot.sqlite3"

Dòng này ĐÈ lên BOT_DB trong .env → chạy bot bằng 2.bat thì dữ liệu ghi vào
%TEMP%\bot.sqlite3, KHÔNG phải data\bot.sqlite3. Hệ quả: bạn tưởng đang dùng DB
cũ nhưng thực ra là DB mới toanh trong thư mục temp (và Windows dọn temp là mất).

Nên làm 1 trong 2:
  (a) Xoá 2.bat, bật API và bot bằng lệnh trực tiếp; hoặc
  (b) Sửa dòng đó thành:
        set "BOT_DB=D:\CRAZYTOP\data\bot.sqlite3"

--------------------------------------------------------------------------------
D. TUYỆT ĐỐI KHÔNG XOÁ (xoá là mất dữ liệu / chết bot)
--------------------------------------------------------------------------------
  ✋ .env                                     — token, khoá API, ADMIN_CHAT_ID
  ✋ data/bot.sqlite3 (+ -wal, -shm)          — điểm, người dùng, phân quyền
  ✋ data/memory.sqlite3 (+ -wal, -shm)       — trí nhớ dài hạn của bot
  ✋ data/telemetry.jsonl                     — dữ liệu train, KHÔNG tái tạo được
  ✋ training/golden_set.jsonl                — bộ eval; thiếu là suite 4 hỏng
  ✋ training/sample.jsonl                    — autotrain.py đọc làm mẫu
  ✋ deploy/*.service, *.timer                — systemd, không nằm trong zip vá
  ✋ core/system_prompt.txt (VI)              — rollback prompt
  ✋ app/__init__.py (0 byte)                 — file đánh dấu package, 0 byte là
                                                ĐÚNG, không phải rác

  Với .git/ (47.7 MB): không phải rác. Giữ nếu bạn dùng git để rollback.
  Nếu chắc chắn không dùng, nén lại cất đi rồi xoá — nhưng mất lịch sử commit.
  Lưu ý: repo đã lỡ commit .cache/, nên nếu vẫn dùng git thì gỡ khỏi index:
      git rm -r --cached .cache __pycache__
      git commit -m "chore: bỏ cache khỏi repo"

--------------------------------------------------------------------------------
E. LỆNH DỌN — LINUX (VPS)
--------------------------------------------------------------------------------
  cd /opt/crazytop          # đổi đúng đường dẫn thật của bạn

  # 1) xem trước sẽ xoá gì (không xoá gì cả)
  find . -type d -name __pycache__ -print | head -50
  du -sh .cache 2>/dev/null

  # 2) xoá cache + bytecode
  find . -type d -name __pycache__ -prune -exec rm -rf {} +
  find . -type f \( -name '*.pyc' -o -name '*.pyo' \) -delete
  rm -rf .cache

  # 3) checkpoint WAL (chạy sau khi đã stop service)
  sudo systemctl stop crazytop
  sqlite3 crazytop_ai.db "PRAGMA wal_checkpoint(TRUNCATE);"
  sudo systemctl start crazytop

  # 4) tài liệu cũ (mục B) — chuyển vào 1 chỗ thay vì xoá hẳn cho an toàn
  mkdir -p docs/archive
  mv HANDOFF_CRAZYTOP_Tier1.txt HUONG_DAN_CAP_NHAT.md BAO_CAO_DON_DEP.txt docs/archive/ 2>/dev/null

  # 5) kiểm tra lại dung lượng
  du -sh /opt/crazytop

--------------------------------------------------------------------------------
F. LỆNH DỌN — WINDOWS PC (D:\CRAZYTOP)
--------------------------------------------------------------------------------
  Mở PowerShell:

  cd D:\CRAZYTOP

  # xem trước
  Get-ChildItem -Recurse -Directory -Filter __pycache__ | Measure-Object
  "{0:N1} MB" -f ((Get-ChildItem .cache -Recurse -File -ErrorAction SilentlyContinue |
      Measure-Object Length -Sum).Sum / 1MB)

  # xoá
  Get-ChildItem -Recurse -Directory -Filter __pycache__ | Remove-Item -Recurse -Force
  Get-ChildItem -Recurse -File -Include *.pyc,*.pyo | Remove-Item -Force
  Remove-Item .cache -Recurse -Force -ErrorAction SilentlyContinue

  # tài liệu cũ
  New-Item -ItemType Directory -Force docs\archive | Out-Null
  Move-Item HANDOFF_CRAZYTOP_Tier1.txt, HUONG_DAN_CAP_NHAT.md, BAO_CAO_DON_DEP.txt docs\archive\ -Force -ErrorAction SilentlyContinue

  ⚠️ Trên Windows không xoá được .db-wal khi bot đang chạy — tắt hết python trước.

--------------------------------------------------------------------------------
G. RÁC Ở CHỖ KHÁC (ngoài thư mục project)
--------------------------------------------------------------------------------
  - Các gói zip cũ: CRAZYTOP.zip (108 MB), CRAZYTOP_v3.1.zip (330 KB) — giữ lại
    ĐÚNG 1 bản gần nhất (v3.1.1) + 1 bản backup trước khi đè. Còn lại xoá.
  - data/uploads/ — file người dùng gửi lên, lớn dần. Sao lưu rồi dọn file cũ
    hơn 30 ngày nếu không cần tra lại.
  - Thư mục log/ hoặc ảnh chụp lỗi cũ (logs/shots nếu có) — xoá theo tháng.

--------------------------------------------------------------------------------
  TÓM LẠI: xoá mục A (~49 MB) là an toàn 100%. Mục B nên chuyển vào
  docs/archive thay vì xoá hẳn. Mục C phải sửa, không phải xoá. Mục D để yên.
================================================================================
