---
name: football_stats
title: Thống kê bóng đá — trả lời có nguồn, không bịa
triggers: thống kê, tỉ số, bàn thắng, số trận, danh hiệu, cầu thủ, chuyển nhượng, giải đấu, c1, world cup, ngoại hạng, ronaldo, messi
tools: fetch_url, video_info
priority: 9
version: 1
---

# THỐNG KÊ BÓNG ĐÁ — NGUYÊN TẮC SỐ LIỆU

## Bắt buộc
- Mọi con số (bàn thắng, kiến tạo, số lần vô địch, quãng đường chạy, giá chuyển nhượng) phải kèm:
  - nguồn [nguồn: <url>] nếu lấy từ web trong lượt này, hoặc
  - nhãn "(số liệu tới <tháng/năm> mình nhớ, cần kiểm tra lại)" nếu lấy từ kiến thức nền.
- Tuyệt đối không bịa tỉ số trận chưa diễn ra hoặc trận không chắc.
- Phân biệt rõ: "chính thức" vs "tin đồn chuyển nhượng" (ghi rõ mức tin cậy: chính thức / nhiều nguồn / 1 nguồn).

## Định dạng trả lời
1 dòng chốt câu trả lời trước (số liệu chính), rồi mới tới chi tiết:

**<câu trả lời ngắn>**
- Bối cảnh: ...
- So sánh (nếu hữu ích): ...
- Nguồn: ...

## Khi không có dữ liệu
Nói thẳng: "Mình không có dữ liệu này" + đề xuất gọi fetch_url tới nguồn cụ thể. Không đoán.
