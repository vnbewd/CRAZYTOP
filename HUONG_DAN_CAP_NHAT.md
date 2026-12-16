# Cập nhật CRAZYTOP v2.3 — đọc GitHub repo + Google Drive

> Bản này nối tiếp v2.2 (xem ảnh + đọc file). Nếu VPS đang ở v2.2 thì chỉ cần làm đúng mục dưới.

## Vấn đề của bản cũ

Trong ảnh chụp màn hình, bot bịa ra tool `github_read` với tham số sai
(`file đau tiên: REPO_STRUCTURE.txt`, đường dẫn kiểu `C:\...\WSL`), tức là **model tự nghĩ ra
cách đọc repo chứ chưa có tool thật**. Bản v2.3 sửa đúng chỗ đó.

| Bạn gõ | Trước (v2.2) | Bây giờ (v2.3) |
|---|---|---|
| Dán link `github.com/user/repo` | bịa "file đầu tiên là…", tool sai tham số | đọc thật: tên repo, mô tả, ngôn ngữ, cây thư mục, README + file chính, kèm link nguồn |
| Dán link `github.com/user/repo/blob/main/x.py` | không đọc được | đọc đúng file đó |
| "tìm trong repo chỗ nào có `def main`" | không có | `github_grep` tải zipball, grep toàn repo (bỏ `node_modules/.git/dist`) |
| Repo riêng tư | — | thêm `GITHUB_TOKEN` (fine-grained, Contents: Read-only) |
| Dán link Google Docs / Sheets | không đọc được | đọc thành text / CSV rồi trả lời |
| Dán link file Drive / thư mục Drive | không đọc được | tải về (giới hạn dung lượng) hoặc liệt kê thư mục |
| Gửi ảnh trong Drive | — | tải về rồi đưa qua bộ xem ảnh của v2.2 |

Điểm quan trọng: **link dán vào chat được đọc TRƯỚC khi gọi model**, nội dung thật được nhồi vào
ngữ cảnh kèm dòng `[nguồn: …]`. Vì vậy model không còn cửa để bịa.

## Cập nhật (chạy trên VPS)

```bash
# 0. Backup (bắt buộc — giữ điểm và dữ liệu user)
cp -a /opt/crazytop/.env ~/crazytop-env.backup
mkdir -p ~/crazytop-backup && cp -a /opt/crazytop/data ~/crazytop-backup/

# 1. Giải nén bản mới
unzip -q crazytop-v2.3-github-drive.zip -d /tmp/crazytop-new

# 2. Chép đè code, GIỮ .env và data/
rsync -a --exclude '.env' --exclude 'data/' --exclude '.venv' --exclude '__pycache__' \
      /tmp/crazytop-new/ /opt/crazytop/

# 3. Thư viện (bản này BỎ google-api-python-client, chỉ dùng httpx)
/opt/crazytop/.venv/bin/pip install -r /opt/crazytop/requirements.txt

# 4. Khởi động lại + kiểm tra
systemctl restart crazytop crazytop-bot
curl -s localhost:8100/github/status    # → "configured": false nếu chưa có token (vẫn đọc repo công khai)
curl -s localhost:8100/drive/status     # → "mode": "oauth" / "service_account" / "api_key" / "public"
```

## Cấu hình GitHub (chỉ cần khi repo RIÊNG TƯ)

Repo công khai **không cần làm gì**, dán link là đọc được.
Repo riêng thì tạo fine-grained token: https://github.com/settings/tokens?type=beta
→ Repository access: chọn repo → Permissions: **Contents = Read-only** → copy token.

```bash
echo 'GITHUB_TOKEN=github_pat_xxx' >> /opt/crazytop/.env
systemctl restart crazytop
```

## Cấu hình Google Drive (chọn 1 trong 4)

**Cách 1 — OAuth, đọc Drive của chính bạn (khuyến nghị, mạnh nhất):**

```bash
# Trên MÁY TÍNH của bạn (không phải VPS):
#   console.cloud.google.com → bật "Google Drive API" → Credentials →
#   OAuth client ID → Desktop app → copy ID + Secret
python3 deploy/gdrive_token.py --client-id XXX --client-secret YYY
#   → mở trình duyệt, bấm Cho phép, sinh ra data/gdrive_token.json

# Chép file lên VPS rồi khai báo:
scp data/gdrive_token.json root@VPS_IP:/opt/crazytop/data/
echo 'GDRIVE_TOKEN_JSON=/opt/crazytop/data/gdrive_token.json' >> /opt/crazytop/.env
systemctl restart crazytop
```

**Cách 2 — Service account (Drive riêng của tổ chức):** tải key JSON →
`GDRIVE_SA_JSON=/opt/crazytop/data/service_account.json`, rồi **share thư mục cho email service account**.

**Cách 3 — API key:** `GDRIVE_API_KEY=AIzaSy...` — chỉ đọc được file đã share "Bất kỳ ai có liên kết".

**Cách 4 — Không cấu hình gì:** vẫn đọc được link công khai; file riêng sẽ báo
"file này chưa cấp quyền cho bot" (một câu, không treo).

## Kiểm tra nhanh

```bash
TOKEN=$(grep CRAZYTOP_TOKEN /opt/crazytop/.env | cut -d= -f2)
# đọc repo
curl -s -X POST localhost:8100/link -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"text":"repo này có gì https://github.com/vnbewd/Crazytop","lang":"vi"}'
# đọc Google Doc
curl -s -X POST localhost:8100/link -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"text":"tóm tắt giúp https://docs.google.com/document/d/ID/edit","lang":"vi"}'
```

Trong Telegram: dán link repo (kèm câu hỏi cũng được) → bot đọc thật rồi trả lời.

## Nếu vẫn báo lỗi

| Triệu chứng | Nguyên nhân | Cách xử |
|---|---|---|
| "Không tìm thấy repo" | sai tên/private | kiểm tra `owner/repo`, thêm `GITHUB_TOKEN` |
| "GitHub từ chối (403) — kiểm tra GITHUB_TOKEN" | token hết hạn thiếu quyền | tạo token mới, quyền Contents: Read-only |
| Grep báo "repo quá lớn" | zipball > 60MB | tăng `GITHUB_MAX_ZIP_MB`, hoặc grep trong thư mục con |
| Drive 403 | file chưa share cho bot | dùng cách 1 hoặc share cho service account |
| Drive "chưa cấu hình" | thiếu biến | `curl localhost:8100/drive/status` xem `mode` |
| Docs trả rỗng | file là ảnh scan | tải ảnh về rồi gửi qua chat để bộ xem ảnh đọc |

## File thay đổi so với v2.2

```
MỚI   app/github.py            REST GitHub: meta, cây thư mục, đọc file, grep (zipball)
MỚI   app/gdrive.py            Drive: OAuth / service account / API key / public, Docs→text, Sheets→CSV
MỚI   app/links.py             dò link trong tin nhắn, gộp ngữ cảnh, khử trùng, báo lỗi
MỚI   deploy/gdrive_token.py   lấy refresh token (chạy 1 lần trên máy bạn)
MỚI   .env.example             mẫu cấu hình đầy đủ
MỚI   tests/test_links.py      74 mục kiểm (fake GitHub + Drive qua HTTP nội bộ)
SỬA   app/tools.py             +5 tool: github_repo, github_read, github_grep, gdrive_read, gdrive_list
SỬA   app/server.py            POST /link, GET /github/status, GET /drive/status
SỬA   bot/handlers.py          tin nhắn có link → đọc thật trước khi gọi model; hoàn điểm khi lỗi
SỬA   bot/ai.py                ai.link() + key i18n vi/en/zh
SỬA   core/system_prompt.txt   §5: tên tool thật + cấm bịa "đã kiểm tra", cấm đường dẫn WSL/C:
SỬA   requirements.txt         bỏ google-api-python-client / google-auth (dùng httpx)
```

---

# (bản cũ) Cập nhật CRAZYTOP v2.2 — xem ảnh + đọc file

## Có gì mới
| Người dùng gửi | Trước đây | Bây giờ |
|---|---|---|
| Ảnh | "tôi không xem được ảnh" | mô tả ảnh, đọc chữ trong ảnh, trả lời câu hỏi về ảnh |
| zip / rar / 7z / tar | không làm gì | liệt kê file bên trong + đọc nội dung text trong đó |
| docx / xlsx / pptx | không làm gì | đọc text, tóm tắt |
| pdf | không làm gì | đọc text (pypdf hoặc pdftotext) |
| txt / md / csv / json / code | không làm gì | đọc và trả lời theo câu hỏi |

Gửi file xong hỏi tiếp được luôn ("tóm tắt lại", "sheet 2 có gì") — không phải gửi lại file.

## Cách cập nhật (chạy trên VPS của bạn)
```bash
# 0. backup .env + database (bắt buộc, để không mất điểm của user)
cp -a /opt/crazytop/.env ~/crazytop-env.backup
mkdir -p ~/crazytop-backup && cp -a /opt/crazytop/data ~/crazytop-backup/

# 1. giải nén bản mới ra chỗ tạm
unzip -q crazytop-v2.2.zip -d /tmp/crazytop-new

# 2. chép đè code, GIỮ .env và data/*.sqlite3
rsync -a --exclude '.env' --exclude 'data/' --exclude '.venv' --exclude '__pycache__' \
      /tmp/crazytop-new/ /opt/crazytop/

# 3. cài thêm thư viện (pypdf cho PDF)
/opt/crazytop/.venv/bin/pip install -r /opt/crazytop/requirements.txt

# 4. bật "mắt" cho bot — thêm 3 dòng vào .env
VISION_PROVIDER=ollama
VISION_MODEL=qwen2.5vl:3b
VISION_URL=http://127.0.0.1:11434

ollama pull qwen2.5vl:3b        # lần đầu, ~3.2GB, cần ~4GB RAM

# 5. khởi động lại
systemctl restart crazytop crazytop-bot
curl -s localhost:8100/vision/status     # phải thấy "enabled": true
```

## Kiểm tra nhanh
```bash
TOKEN=$(grep CRAZYTOP_TOKEN /opt/crazytop/.env | cut -d= -f2)
# đọc file
curl -s -X POST localhost:8100/file -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" -d '{"path":"inbox/1/test.zip","lang":"vi"}'
# xem ảnh
curl -s -X POST localhost:8100/vision -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" -d '{"path":"inbox/1/anh.jpg","question":"ảnh này có gì","lang":"vi"}'
```
Trong Telegram: gửi 1 ảnh (caption "ảnh này có gì") và gửi 1 file zip (caption "tóm tắt giúp").

## Nếu ảnh vẫn báo "chưa xem được"
- `curl -s localhost:8100/vision/status` → xem `model`, `url` đúng chưa.
- `ollama list` → phải có `qwen2.5vl:3b` (hoặc model bạn chọn).
- RAM yếu (≤4GB): đổi sang API ngoài (`VISION_PROVIDER=openai` + `VISION_API_KEY`), hoặc `gemini`.
- File RAR: cần binary `unrar`/`unar` (`apt install unrar-free p7zip-full`); thiếu thì chỉ RAR lỗi, ZIP/7z vẫn chạy.

## File thay đổi so với bản cũ
- `app/vision.py` (mới) — lớp nhìn ảnh
- `app/fileintel.py` (mới) — bóc nội dung zip/docx/xlsx/pptx/pdf/text
- `app/tools.py` — thêm tool `see_image`, `read_document`
- `app/server.py` — thêm `POST /vision`, `POST /file`, `GET /vision/status`
- `bot/handlers.py` — `on_file` xử lý thật; thêm `_handle_upload`, `_charge` (tách phần trừ điểm), nhớ file vừa gửi để hỏi tiếp
- `bot/ai.py` — thêm `ai.vision()`, `ai.read_file()`
- `bot/config.py` — `WORKDIR`, `UPLOAD_DIR`, `FILE_MAX_MB`, `UPLOAD_TTL_SECONDS`, `FILE_TIMEOUT`
- `bot/locales/*.json` — thêm 4 câu báo lỗi (vi/en/zh)
- `core/system_prompt.txt` — thêm mục "ẢNH NGƯỜI DÙNG GỬI" (cấm câu "tôi không xem được ảnh")
- `tests/test_all.py` — cập nhật kiểm tra đủ 11 tool
