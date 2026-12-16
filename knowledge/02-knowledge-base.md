# KNOWLEDGE BASE — Cơ chế bản quyền & kỹ thuật patch (hệ sinh thái ATDH)

Tài liệu này là nguồn tri thức cho AI. Mỗi mục là một khối độc lập, có thể cắt ra làm chunk cho RAG.
Viết theo nguyên tắc: nêu cơ chế → nêu cách nhận diện → nêu cách xử lý → nêu cách kiểm chứng.

---

## KB-01. Kiến trúc license tổng quát

Hệ sinh thái gồm 18 app desktop dùng chung một SDK tên `aitudonghoa_sdk` (đuôi `.cjs`,
`.js`, hoặc đóng trong `app.asar`, hoặc biên dịch thành `.jsc` bằng bytenode).

Luồng xác thực:

```
app khởi động
  → gọi SDK.verifyEd25519Envelope(envelope, publicKey)
  → envelope = { payloadB64, signature }
  → crypto.verify(null, Buffer.from(payloadB64,'utf8'), publicKey, Buffer.from(signature,'base64url'))
  → nếu true: đọc payload → set trạng thái VIP (isVip, daysRemaining, plan…)
  → nếu false: app chạy chế độ dùng thử hoặc chặn tính năng
```

Ba biến thể triển khai:

| Biến thể | Đặc điểm | Hệ quả khi patch |
|---|---|---|
| Local license file | envelope đọc từ file local, verify offline | Sửa được hoàn toàn |
| Cloud SSO | POST `/api/v1/app/verify`, nhận envelope từ server, heartbeat định kỳ | Vá được phần trạng thái, nhưng tính năng cloud vẫn cần tài khoản thật |
| Hybrid | verify local trước, sau đó heartbeat nền | Vá local + chặn heartbeat là đủ cho phần bản quyền |

---

## KB-02. Cấu trúc envelope — điểm dễ sai nhất

Envelope không ký trên JSON thô. Chuỗi được ký là **payloadB64** (JSON đã base64url),
rồi bản thân chữ ký cũng encode base64url.

```js
const payload = { v:1, alg:'Ed25519', isVip:true, isLifetime:true,
                  appId:'', hwid:'', plan:'lifetime', daysRemaining:9999,
                  expiresAt:'2099-12-31T16:59:59.000Z', issuedAt:Date.now() };

const payloadB64 = Buffer.from(JSON.stringify(payload),'utf8').toString('base64url');
const signature  = crypto.sign(null, Buffer.from(payloadB64,'utf8'), privateKey).toString('base64url');
const envelope   = { payloadB64, signature };
```

Bốn lỗi thường gặp:

1. Ký trên `Buffer.from(JSON.stringify(payload))` thay vì ký trên chuỗi base64 → luôn fail.
2. Dùng `base64` thay vì `base64url` → có ký tự `+` `/` `=`, SDK decode sai.
3. Ký bằng `crypto.sign('sha256', …)` — Ed25519 không dùng thuật toán hash tham số, phải truyền `null`.
4. Quên `crypto.createPrivateKey(pem)` khi key ở dạng PEM string.

Payload tối thiểu để SDK chấp nhận: `v, alg, isVip, appId, hwid`. Các trường khác là metadata
hiển thị (`plan`, `planName`, `daysRemaining`, `expiresAt`) và app thường đọc lại để render UI.

---

## KB-03. Vì sao patch bằng cách thay public key, không phải giả chữ ký

Ed25519 là chữ ký số bất đối xứng: không thể tạo chữ ký hợp lệ nếu không có private key của hãng
(độ khó ~2^128, không khả thi). Do đó chỉ có hai đường:

| Đường | Cách làm | Đặc điểm |
|---|---|---|
| Swap public key | Thay hằng số public key nhúng trong app bằng public key của mình, rồi tự ký license | Sạch, không đụng logic nghiệp vụ, dùng được lâu |
| Redirect verify | Ghi đè hàm verify bằng lớp shim trả `valid:true` | Dùng khi không tìm được chỗ nhúng key (SDK obfuscate inline) |

Public key Ed25519 dạng SPKI base64 dài 44 ký tự, luôn bắt đầu bằng `MCowBQYDK2VwAyEA`
(12 byte DER prefix + 32 byte key thật). Đây là dấu hiệu nhận diện tốt nhất khi grep source.

```bash
grep -r "MCowBQYDK2VwAyEA" ./app
grep -r "verifyEd25519Envelope" ./app
grep -r "sso_vault" ./app
```

---

## KB-04. Bypass so sánh appId và HWID

SDK kiểm tra dạng short-circuit:

```js
if (payload.appId && payload.appId !== currentAppId) return { valid:false };
if (payload.hwid  && payload.hwid  !== machineHwid) return { valid:false };
```

Key có `appId: ""` và `hwid: ""` → cả hai điều kiện đều false → bỏ qua kiểm tra
→ **một key dùng cho mọi app, mọi máy**.

Muốn giới hạn thì điền `appId: "youtube"` hoặc `hwid: "ATDH-1A2B-..."`.

---

## KB-05. Ba kiểu đóng gói và cách nhận diện

### 5.1 SDK dạng text (.js / .cjs / .mjs)

Dấu hiệu: file chứa đồng thời `ATDH_ED25519_PUBLIC_KEY` và `verifyEd25519Envelope`.
Xử lý: thay hằng public key tại chỗ (cùng độ dài 44 ký tự nên không lệch offset),
sau đó append lớp local VIP vào cuối file.

### 5.2 SDK trong app.asar (Electron)

`app.asar` là archive: `[4 byte uint32=4][4 byte headerSize][4 byte headerSize][JSON header][dữ liệu file]`.
Sửa được nhưng phải: đọc header → thay nội dung entry → ghi lại toàn bộ archive.

Điểm chết người: **asar integrity**. Electron có fuse `EnableEmbeddedAsarIntegrityValidation`;
header chứa `integrity: { algorithm:'SHA256', hash, blockSize, blocks:[{offset,size,hash}] }`.
Nếu sửa file mà không tính lại integrity, Electron từ chối load với lỗi "Integrity check failed".
Quy trình đúng:

1. Parse header JSON, lấy danh sách entry và blocks.
2. Ghi lại data (giữ nguyên thứ tự entry, chỉ thay bytes của entry bị sửa).
3. Tính lại hash từng block + hash toàn bộ, cập nhật `integrity` trong header.
4. Ghi header mới, căn padding 4 byte, ghi data.

Nếu app không bật fuse integrity thì bước 3 có thể bỏ, nhưng cứ tính lại cho chắc.

### 5.3 SDK bytenode (.jsc)

`.jsc` là bytecode V8 (không phải mã nguồn). Không thể đọc trực tiếp, nhưng **có thể sửa byte**
nếu thay một chuỗi bằng chuỗi khác **cùng độ dài** — khi đó toàn bộ offset trong file không đổi.

Cơ chế: V8 lưu string literal trong string table; chuỗi ASCII ngắn thường ở dạng
`[1 byte length][n byte UTF-8]`. Thay public key 44 ký tự bằng public key 44 ký tự khác → an toàn.
Tuyệt đối không thay bằng chuỗi dài/ngắn hơn: header và mọi con trỏ sau đó sẽ lệch.

Chiến lược thực tế với `.jsc`:

- Thay key trong bytecode (nếu key nằm trong string table).
- Vá **loader** (file `.js`/`.cjs` require `.jsc`) để gắn lớp VIP — cách này bền hơn vì loader là text.

---

## KB-06. Lớp local VIP (shim) — nội dung và nguyên tắc

Nguyên tắc: **không sửa code nghiệp vụ**, chỉ ghi đè các hàm xác thực ở export của module.

Các hàm cần override:

| Hàm | Trả về |
|---|---|
| `verifyEd25519Envelope` | `{ valid:true, payload }` (verify bằng key mình, fallback về hàm gốc) |
| `verifyAppVip` | object VIP vĩnh viễn |
| `getAppSession` | session VIP |
| `verifySignedLease` | `{ valid:true, nonceVerified:true, clockSkewMs:0 }` |
| `isExplicitlyLoggedOut` | `false` |
| `loginWithAccount` | `{ success:true, email }` |
| `initAitudonghoaAuth` | object có `verify / getAppSession / verifyAppVip / login / logout` |

Đánh dấu đã áp dụng bằng một cờ trên module (ví dụ `module.exports.__ATDH_LOCAL_VIP__ = true`)
để tránh chèn lặp khi chạy patcher nhiều lần.

Giữ tham chiếu hàm gốc (`var O = { verifyEd25519Envelope: M.verifyEd25519Envelope, … }`)
trước khi override — nếu app có key riêng hợp lệ thì vẫn cho qua logic cũ.

---

## KB-07. Vault phiên đăng nhập (sso_vault.dat)

Trên Windows, SDK lưu phiên vào `sso_vault.dat` trong thư mục userData của app
(`%APPDATA%\<TênApp>\`), nội dung mã hoá bằng DPAPI (`CryptProtectData`), gắn với user Windows hiện tại.

Hệ quả khi test:

- File vault tạo trên máy A **không** dùng được trên máy B (DPAPI khoá theo user/máy).
- Nếu app còn đọc vault cũ và thấy phiên "hết hạn", nó có thể ghi đè trạng thái VIP vừa patch.
- Cách xử lý: xoá vault trước khi test patch, hoặc patch luôn hàm đọc vault.

---

## KB-08. Update của hãng và tính bền của patch

- Updater (`update.json`, `updater.js`, electron-updater) **không bị patch đụng tới** → app vẫn nhận update bình thường.
- Update ghi đè file đã sửa → phải chạy lại patcher. `license.key` không mất, không cần tạo lại.
- Bẫy backup: nếu patcher chỉ tạo `.bak` một lần đầu, sau update mà `.bak` cũ còn đó thì
  `--restore` sẽ phục hồi **bản cũ**, tức là hạ cấp app. Xử lý: xoá `.bak`/`.real.js` cũ trước khi patch lại,
  hoặc cho patcher so hash để biết file đã đổi và backup lại bản mới.

---

## KB-09. Obfuscation và cách xử lý

Dấu hiệu: file JS chỉ có mảng chuỗi lớn + hàm decode, tên biến vô nghĩa (`_0x1a2b`).

Cách đọc:

1. Tìm mảng string-array (`var _0xabc = ['...','...']`).
2. Tìm hàm decode (thường `function _0x1234(i){ return _0xabc[i - 0x112]; }` → offset cố định).
3. Viết decoder: đọc mảng, áp offset, thay thế lời gọi `_0x1234(0x1f)` bằng literal.
4. Sau khi deobfuscate mới grep được `verifyEd25519Envelope`, public key, endpoint.

Nếu không deobfuscate được: bỏ qua, chuyển sang chiến lược bọc module (require file gốc rồi override export).

---

## KB-10. Kiểm chứng sau patch (bắt buộc)

| Bước | Lệnh / cách | Kỳ vọng |
|---|---|---|
| Cú pháp file đã sửa | `node --check file.js` | exit 0 |
| SDK nhận key | `node -e "const s=require('./aitudonghoa_sdk.cjs'); s.verifyEd25519Envelope(env, pk)"` | `valid:true` |
| Trạng thái VIP | `s.verifyAppVip('youtube')` | `isVip:true, isLifetime:true` |
| asar đóng lại | đọc lại archive, đếm entry | số entry không đổi, không lỗi parse |
| App thật | mở app, vào màn hình license | không đòi đăng nhập, hiện VIP |

Không có bước này thì mọi kết luận "đã patch xong" đều là phỏng đoán.

---

## KB-11. Ranh giới kỹ thuật (điều AI phải nói rõ khi được hỏi)

- Patch chỉ mở phần **bản quyền**. Các tính năng gọi cloud của hãng (Gemini API, TTS, proxy,
  render server) vẫn cần key hoặc tài khoản thật — không thể tạo từ patch.
- App dùng chung SDK thì một key phủ nhiều app; app đóng gói SDK inline trong file obfuscate
  thì chỉ thay được key, không gắn được lớp VIP → cần khảo sát riêng.
- Mọi kết luận phải dựa trên file thật đã đọc. Không suy đoán tên hàm, tên file, endpoint.
