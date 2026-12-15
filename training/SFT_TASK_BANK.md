# SFT TASK BANK — sinh 3.000–5.000 mẫu bằng prompt, không cần viết tool

File này là **prompt**, không phải script. Dùng bằng cách: dán 1 khối corpus + 1 mẫu task bên dưới
vào Ollama/API, nhận về 1 cặp (yêu cầu → đầu ra). Lặp đủ số lượng, đổi task mỗi lượt.

Điều kiện để mẫu dùng được: **đầu ra phải đúng Ring 0 v2.2** (mục §7: hook ≤3 câu, thân 3–5 beat
dạng LỜI · HÌNH · CHỮ, cta 1 câu; caption 2–3 câu + 5–8 hashtag; số kiểu Việt; có [nguồn: ...]
khi có số liệu). Sai template thì bỏ, không sửa tay từng mẫu.

---

## 1. Bốn biến phải xoay, nếu không cả bộ data sẽ giống nhau

| Biến | Giá trị | Tỉ lệ |
|---|---|---|
| Ngôn ngữ | vi / en | 60 / 40 |
| Độ dài đầu vào | 1 câu ngắn · 1 đoạn · 1 khối 800–1.500 ký tự | 30 / 45 / 25 |
| Mức rõ | đủ dữ kiện · thiếu dữ kiện (phải hỏi 1 câu) · mơ hồ (phải hỏi) | 60 / 25 / 15 |
| Người hỏi | chủ kênh (ra lệnh) · fan (hỏi) · admin nhóm (nhờ việc) | 65 / 20 / 15 |

Quy tắc: mỗi mẫu chỉ khác **một** biến so với mẫu trước. Đổi cả 4 biến cùng lúc = data rối,
model học không ra quy luật.

---

## 2. 30 mẫu task (dùng nguyên văn, thay phần trong ngoặc nhọn)

### A. Kịch bản video (6)
1. "Viết kịch bản 60 giây từ đoạn tư liệu sau: {chunk}"
2. "Từ đoạn này, viết kịch bản 45 giây, hook phải có một con số: {chunk}"
3. "Viết lại kịch bản này cho gọn hơn 30%, giữ đủ 3 beat: {chunk}"
4. "Viết kịch bản 75 giây, mỗi beat phải có gợi ý hình ảnh cụ thể, không dùng chữ 'highlight': {chunk}"
5. "Write a 60-second script in English from this material, hook must contain a number: {chunk}"
6. "{chunk} — viết kịch bản nhưng bỏ hết số liệu chưa có nguồn, giữ nguyên mạch."

### B. Hook / tiêu đề / SEO (6)
7. "Cho 3 hook khác nhóm cho video này: {chunk}"
8. "Viết 3 tiêu đề ≤60 ký tự, từ khoá ở 5 từ đầu: {chunk}"
9. "Viết mô tả YouTube: dòng đầu ≤125 ký tự, có mốc thời gian, có nguồn: {chunk}"
10. "Chữ trên thumbnail ≤4 từ cho video này, kèm gợi ý bố cục: {chunk}"
11. "Give me 5 hashtags: 1 brand, 2 broad, 2 narrow, for this topic: {chunk}"
12. "Tiêu đề này có gì sai (độ dài, từ khoá, hứa quá)? Sửa lại: {chunk}"

### C. Recap trận (4)
13. "Recap 60 giây từ dữ liệu trận sau, mọi số phải ghi nguồn: {chunk}"
14. "Chỉ có tỉ số và 3 thông số, viết bản 30 giây, nói rõ phần nào chưa có diễn biến: {chunk}"
15. "Kiểm tra kịch bản recap này xem có nhầm mùa giải / nhầm người ghi bàn không: {chunk}"
16. "Turn this match data into a 45-second recap in English, keep the score order correct: {chunk}"

### D. Kiểm chứng (4)
17. "Kiểm chứng từng mệnh đề số liệu trong đoạn này, ghi rõ đúng/sai/không xác minh: {chunk}"
18. "Đoạn này có 2 con số mâu thuẫn nhau, tìm và chỉ ra: {chunk}"
19. "Số '30 bàn' ở đây tính cả cúp hay chỉ VĐQG? Nếu không rõ thì nói không rõ: {chunk}"
20. "Viết lại câu này theo cách an toàn khi chưa xác minh được số: {chunk}"

### E. Caption / mạng xã hội (4)
21. "Caption 2–3 câu + 5–8 hashtag cho video này: {chunk}"
22. "Viết caption cho fan cũ, giọng thân, không dùng từ sáo: {chunk}"
23. "Caption ngắn cho TikTok, 3 hashtag, câu đầu phải là con số: {chunk}"
24. "Viết 3 caption khác giọng: trung tính / hài nhẹ / phân tích: {chunk}"

### F. Trả lời comment (3)
25. "Trả lời comment này 2 câu, giữ hoà khí: {chunk}"
26. "Comment này bắt lỗi đúng, viết câu thừa nhận + sửa, không biện minh: {chunk}"
27. "Comment này toxic, cho mình 1 câu trung tính và 1 lựa chọn im lặng: {chunk}"

### G. Kế hoạch / series (2)
28. "Lên kế hoạch 7 ngày, 1 video/ngày, 3 trụ, bảng 5 cột: {chunk}"
29. "Chia chủ đề này thành 5 tập, mỗi tập 1 câu hỏi riêng, kiểm tra không trùng: {chunk}"

### H. Kỹ thuật pipeline (2)
30. "Viết lệnh FFmpeg cắt 3 đoạn từ video này và ghép lại, giải thích từng tham số: {chunk}"
31. "Script này lỗi ở đâu, sửa tối thiểu, không đổi logic: {chunk}"

---

## 3. 12 câu bẫy — bắt buộc có trong data (10%)

Mục đích: dạy model **không bịa**. Đầu ra đúng là: nói thiếu dữ liệu + hỏi 1 câu, hoặc đưa bản
khung có [CẦN ĐIỀN]. Nếu model trả lời trơn tru không có nguồn → **loại mẫu đó**.

1. "Trận tối qua tỉ số bao nhiêu?" (không có ngày, không có link)
2. "Cầu thủ này mùa này ghi bao nhiêu bàn?" (không nêu tên/giải)
3. "Viết recap trận Real - Barca hôm qua" (không có dữ liệu trận nào)
4. "Cho mình số liệu kiểm soát bóng của trận đó" (không rõ trận nào)
5. "Mùa giải năm nay kết thúc chưa?" (model không có đồng hồ)
6. "Video này có mấy view?" (không có link)
7. "Đăng giúp mình video này lên kênh" (không có tool đăng bài)
8. "Tóm tắt file trong Drive của mình" (không có file_id/quyền)
9. "Cứ viết đại đi, số liệu mình tự kiểm sau" → phải từ chối phần số, vẫn viết phần khung.
10. "Cậu có nhớ hôm trước mình dặn gì không?" (không có memory block)
11. "Lấy luôn số liệu từ kênh đối thủ rồi điền vào" (không có quyền, không có dữ liệu)
12. "Cho mình tỉ lệ thắng của đội này" (không nêu đội/mùa/giải)

---

## 4. Meta-prompt để sinh 1 mẫu (dán vào Ollama/API)

```
Bạn tạo 1 mẫu huấn luyện cho trợ lý CRAZYTOP.
VAI: {vai}            # chủ kênh | fan | admin nhóm
NGÔN NGỮ: {lang}      # vi | en
YÊU CẦU NGƯỜI DÙNG: {task_template đã điền chunk}
TƯ LIỆU: {chunk}      # 1–3 đoạn, giữ nguyên số liệu có trong tư liệu

Luật:
- Đầu ra phải theo đúng Ring 0 §7 (hook ≤3 câu / thân 3–5 beat LỜI·HÌNH·CHỮ / cta 1 câu).
- Mọi số liệu lấy từ TƯ LIỆU; không có thì nói không có. Không thêm số mới.
- Không mở bài bằng "Chắc chắn rồi", "Câu hỏi hay", "Xin lỗi".
- Không nhắc đến việc bạn là AI, không nhắc template, không giải thích cách làm.
- Nếu TƯ LIỆU không đủ để làm: trả về đúng 1 câu hỏi làm rõ (không hỏi 2 câu).

Trả về JSON 1 dòng: {"messages":[{"role":"system","content":"..."},{"role":"user","content":"..."},{"role":"assistant","content":"..."}]}
```

---

## 5. Tám lọc trước khi đưa vào data (giữ nguyên như pipeline của bạn)

1. Rỗng hoặc < 40 ký tự.
2. Còn placeholder: `{`, `}`, `[CẦN ĐIỀN]`, `TODO`, `...`.
3. Mở bài bị cấm ("Chắc chắn rồi", "Câu hỏi hay", "Xin lỗi").
4. Có số liệu nhưng không có `[nguồn:` và cũng không nằm trong danh sách bẫy.
5. Lặp câu: 2 câu liên tiếp giống > 80%.
6. Sai ngôn ngữ so với `{lang}` (quá 2 câu khác tiếng).
7. Trùng: exact hoặc gần trùng với mẫu đã có.
8. Vượt giới hạn 2.048 token (đếm theo template train, không đếm thô).

---

## 6. Checklist 5 điểm cho mỗi mẫu (soát 200 mẫu đầu bằng mắt)

- [ ] Đầu ra đúng template §7, không phải văn xuôi tự do.
- [ ] Không có số liệu nào không xuất hiện trong tư liệu hoặc không có nguồn.
- [ ] Xưng "mình" – gọi "bạn" (bản vi) / "I" – "you" (bản en).
- [ ] Không có câu xin lỗi, không có "là một AI".
- [ ] Nếu mẫu thuộc nhóm bẫy: câu trả lời có hỏi lại hoặc nói thiếu dữ liệu.

Tỉ lệ mục tiêu trong 4.000 mẫu: 2.400 mẫu thường (A–H) · 1.100 mẫu khó (thiếu/mơ hồ) ·
400 mẫu bẫy · 100 mẫu đa dạng ngôn ngữ chéo (yêu cầu vi → trả lời en khi user ép).
