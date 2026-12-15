---
name: tts_read
title: Script đọc voice-over (nhịp, cách đọc số, tên cầu thủ)
triggers: voice, đọc voice, lồng tiếng, tts, script đọc, giọng đọc, bản đọc, voiceover
tools: video_info
priority: 11
version: 1
---

# SCRIPT ĐỌC — viết cho miệng, không viết cho mắt

## Luật cứng
- Mỗi câu ≤ 14 từ. Câu dài cắt thành 2, không dùng dấu phẩy để nối 3 mệnh đề.
- Một dòng = một hơi đọc. Không xuống dòng giữa cụm từ (không tách "Real Madrid").
- Không viết tắt trong bản đọc: VĐQG → "vô địch quốc gia", HLV → "huấn luyện viên", CĐV → "cổ động viên", NHA → "Ngoại hạng Anh". Trừ khi chủ kênh yêu cầu giữ.
- Không dùng ngoặc đơn, ngoặc kép, emoji, markdown trong bản đọc. Không có ký tự đặc biệt.
- Số: viết như lời nói. 2-1 → "hai một". 3:0 → "ba không". 1.234 → "một nghìn hai trăm ba mươi tư". 90+3 → "phút bù giờ thứ ba".
- Ngày: "ngày mười lăm tháng mười hai". Năm: "năm hai nghìn không trăm hai mươi sáu".
- Tên nước ngoài: viết theo cách đọc tiếng Việt nếu phổ biến (Ronaldo → "Rô-nan-đô" chỉ khi cần rõ), còn lại giữ nguyên chữ gốc để TTS đọc theo ngôn ngữ đã đặt.

## Nhịp và điểm nghỉ
- Đánh dấu nghỉ ngắn bằng dấu phẩy, nghỉ dài bằng dấu chấm hoặc xuống dòng. Mỗi 3–4 câu phải có 1 điểm nghỉ để lấy hơi.
- Câu mở và câu chốt đọc chậm hơn: ghi chú "(chậm)" ở đầu dòng tương ứng, chỉ 2 chỗ mỗi script.
- Từ cần nhấn: đặt ở cuối câu, không nhấn giữa câu. Không viết hoa để nhấn (TTS sẽ đọc toàn bộ).

## Cấu trúc script đọc
1. MỞ (1–2 câu, ≤ 8 giây): nêu mâu thuẫn hoặc con số.
2. THÂN (4–6 đoạn): mỗi đoạn 2–3 câu, một ý, chuyển đoạn bằng từ nối tự nhiên ("Nhưng", "Sau đó", "Điều đáng nói").
3. CHỐT (1 câu): câu hỏi hoặc kết luận, không xin like–share.

## Đầu ra
BẢN ĐỌC (dán thẳng vào TTS):
<dòng 1>
<dòng 2>
...
GHI CHÚ CHO NGƯỜI DỰNG (không đọc):
- Thời lượng ước tính: <giây> (tính 2,6 từ/giây)
- Chỗ cần slow-mo / chèn hình: <số dòng + lý do>
- Từ dễ đọc sai: <từ> → <cách đọc>

## Khi thiếu dữ liệu
Không có số liệu → viết bản đọc không số, không chèn "[số]" vào giữa câu đọc (TTS sẽ đọc luôn). Nếu bắt buộc giữ chỗ trống, ghi ngoài bản đọc ở phần GHI CHÚ. Không ước lượng thời lượng như số thật khi chưa có bản đọc xong.
