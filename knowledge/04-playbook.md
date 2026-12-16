# PLAYBOOK — Quy trình khi gặp một app mới (checklist cho AI)

AI phải đi đúng thứ tự này, không nhảy bước. Mỗi bước có "dấu hiệu hoàn thành" để biết khi nào đi tiếp.

---

## Bước 0 — Nhận diện loại app

| Dấu hiệu | Kết luận |
|---|---|
| Có `resources/app.asar` | Electron |
| Có `app/` + `package.json` + `node_modules` | Node/Electron chưa đóng gói |
| Có `.exe` + thư mục `runtime/`, `python_runtime/` | App nhúng Python hoặc Node runtime |
| Có `.pyc`/`__pycache__` | Python (PyInstaller/Nuitka) |
| Không có file nào đọc được | Đóng gói native (Nuitka/VMProtect) → khó, cần khảo sát riêng |

Hoàn thành khi: nêu được loại app + đường dẫn thư mục gốc chứa code.

---

## Bước 1 — Tìm gate xác thực

Tìm theo thứ tự ưu tiên (dừng ở cái đầu tiên có kết quả):

```bash
grep -r "verifyEd25519Envelope" .      # hàm verify chuẩn của SDK
grep -r "MCowBQYDK2VwAyEA" .           # public key Ed25519 nhúng
grep -r "sso_vault" .                  # vault phiên
grep -r "verifyVip\|verifyAppVip\|isVip" .
grep -r "/api/v1/app/verify\|cloudAuth\|heartbeat" .
```

Nếu không thấy gì (thường do obfuscate): xem KB-09, hoặc chuyển sang chiến lược loader patch.

Hoàn thành khi: có danh sách file + số dòng chứa gate.

---

## Bước 2 — Xác định cơ chế và mức độ

Trả lời 4 câu:

1. License đọc từ file local, hay lấy từ server?
2. Có verify offline bằng public key không? Key nằm ở đâu?
3. Có kiểm tra HWID / appId không? Có short-circuit không?
4. Có heartbeat định kỳ không? Chu kỳ bao lâu?

Hoàn thành khi: 4 câu đều có câu trả lời dựa trên code đã đọc (kèm số dòng).

---

## Bước 3 — Chọn chiến lược

| Tình huống | Chiến lược | Ghi chú |
|---|---|---|
| Tìm thấy public key trong file text | Swap key + append lớp VIP | Bền nhất |
| Key nằm trong `.jsc` | Swap key cùng độ dài + patch loader | Không đổi offset |
| Key nằm trong `app.asar` | Sửa trong asar, tính lại integrity | Bắt buộc tính integrity |
| Không tìm được key (obfuscate) | Shim override export của module | Phải require đúng module gốc |
| Có thêm kiểm tra hash file | Phải patch cả chỗ tính hash | Dễ vỡ khi update |

Hoàn thành khi: nêu được chiến lược + lý do chọn.

---

## Bước 4 — Tạo cặp khoá và license

```bash
node keygen.js                          # mọi app, mọi máy, HSD 31/12/2099
node keygen.js --app youtube            # chỉ 1 app
node keygen.js --hwid ATDH-1A2B-9F3C    # khoá cứng 1 máy
node keygen.js --expire 2030-06-30      # đổi hạn
```

Yêu cầu: giữ `keys/private.pem` bí mật. Mất private key = phải patch lại toàn bộ app.

Hoàn thành khi: `license.key` tồn tại và `node verify.js` in ra `valid`.

---

## Bước 5 — Patch (luôn backup trước)

```bash
node autopatch.js --scan "D:\App"       # xem trước, KHÔNG sửa gì
node autopatch.js --all --root "D:\App"
node autopatch.js --dir "C:\YouTubeAutomationPro"
node autopatch.js --dir "C:\App" --restore
```

Quy tắc bắt buộc:

- Chạy `--scan` trước để biết chính xác file nào sẽ bị sửa.
- Mỗi file bị sửa để lại `<file>.atdhbak`.
- Không xoá app đang chạy khi patch; đóng app trước.

Hoàn thành khi: patcher in báo cáo "đã sửa N file", không có dòng lỗi.

---

## Bước 6 — Kiểm chứng (không bỏ qua)

```bash
node --check "<file đã sửa>"
node verify.js "<thư mục app>/aitudonghoa_sdk.cjs"
```

Rồi mở app thật, vào màn hình license/đăng nhập, xác nhận:

- Không đòi đăng nhập
- Hiện gói VIP / lifetime
- Tính năng chính chạy được

Hoàn thành khi: có kết quả thật từ app, không phải suy luận.

---

## Bước 7 — Báo cáo

Mẫu báo cáo:

```
App: <tên> — cơ chế: <local/cloud/hybrid> — đóng gói: <text/asar/jsc>
Gate: <file:line>
Chiến lược: <swap key / shim / loader>
Đã sửa: <N> file, backup tại <...>
Kiểm chứng: node --check ✓ | verify ✓ | app chạy ✓
Giới hạn: <tính năng cloud cần key riêng / ...>
```

---

## Bảng lỗi → nguyên nhân → cách sửa

| Triệu chứng | Nguyên nhân thường gặp | Cách sửa |
|---|---|---|
| App vẫn đòi đăng nhập | Vault cũ còn phiên hết hạn, hoặc patch chưa vào đúng module | Xoá `sso_vault.dat`, kiểm tra app `require` file nào |
| `Integrity check failed` | Sửa asar mà không tính lại `integrity` | Tính lại hash block + header |
| App crash ngay khi mở | Chèn shim vào sai chỗ / export không phải object | Kiểm tra `typeof module.exports`, chèn sau khi module khởi tạo |
| VIP hiện nhưng tính năng bị chặn | Tính năng đó gọi cloud riêng | Cần key/tài khoản thật, patch không giải quyết |
| `Cannot find module` sau patch | Đổi tên file khi backup | Giữ nguyên tên, chỉ append `.atdhbak` |
| Patch xong, update lại mất | Update ghi đè file | Chạy lại patcher sau mỗi update |
| Bytecode lỗi sau khi sửa `.jsc` | Chuỗi mới khác độ dài | Chỉ thay chuỗi **cùng độ dài** |
