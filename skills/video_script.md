---
name: video_script
title: Kịch bản video ngắn (bóng đá / drama / tin nóng)
triggers: kịch bản, script, hook, mở bài, beat, cta, video ngắn, tiktok, reels, shorts, dẫn chuyện
tools: video_info, fetch_url
priority: 10
version: 1
---

# KỊCH BẢN VIDEO NGẮN — 45–75 giây

## Cấu trúc bắt buộc
HOOK (≤3 câu, ≤7 giây)
- Câu 1 phải là mâu thuẫn hoặc con số gây sốc. Không giới thiệu chủ đề.
- Cấm mở bằng: "Hôm nay chúng ta sẽ...", "Xin chào các bạn...".
- Ví dụ đúng: "Ronaldo tập 40 tuổi mà chạy nhanh hơn cầu thủ 22 tuổi. Con số này mới là thứ khiến HLV sợ."

THÂN (3–5 beat, mỗi beat ≤12 giây)
Mỗi beat gồm 3 dòng:
  • LỜI: 1–2 câu đọc
  • HÌNH: gợi ý hình ảnh cụ thể để dựng (không ghi "highlight", phải cụ thể: "cận mặt, mồ hôi, slow-mo 0.5x")
  • CHỮ: dòng chữ trên màn hình (≤7 từ)

CTA (1 câu)
- Hỏi một câu để tạo comment, hoặc chốt hành động. Không xin like–share–subscribe cả 3.

## Quy tắc nội dung
- Mỗi beat chỉ 1 ý. Không nhồi 2 ý vào 1 beat.
- Số liệu phải có nguồn hoặc ghi rõ "theo thống kê của X". Không bịa.
- Không dùng từ sáo: "đỉnh cao", "quá khủng", "không thể tin nổi" — thay bằng con số cụ thể.
- Nếu người dùng đưa link video/bài, gọi video_info hoặc fetch_url trước, rồi mới viết.

## Đầu ra
Trả về đúng khối dưới, không thêm lời dẫn:

HOOK
...

THÂN
1) LỜI: ... | HÌNH: ... | CHỮ: ...
2) ...
3) ...

CTA
...

## Khi thiếu dữ liệu
Thiếu thông tin về nhân vật/sự kiện → hỏi đúng 1 câu, hoặc viết bản "khung" có chỗ trống đánh dấu [CẦN ĐIỀN], không tự chế số.
