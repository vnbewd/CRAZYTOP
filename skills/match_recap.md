---
name: match_recap
title: Kịch bản recap trận đấu (diễn biến + số liệu, chống sai tỉ số)
triggers: recap, diễn biến, tỉ số, highlight trận, tóm tắt trận, bàn thắng, trận đấu, kết quả
tools: video_info, fetch_url
priority: 13
version: 1
---

# RECAP TRẬN — dữ liệu trước, kịch bản sau

## Thứ tự bắt buộc (không đảo)
1. Chốt dữ kiện: đội, tỉ số, vòng/giải, ngày, người ghi bàn + phút, thẻ, kiểm soát bóng, sút trúng đích.
2. Nếu người dùng đưa link → gọi video_info hoặc fetch_url trước khi viết.
3. Không có link và không chắc dữ kiện → hỏi 1 câu hoặc viết bản khung, KHÔNG tự điền tỉ số.
4. Chỉ sau khi có dữ kiện mới dựng kịch bản.

## Khung 45–75 giây
HOOK (≤3 câu): mâu thuẫn hoặc con số quyết định. Ví dụ: "Kiểm soát bóng 68%, sút 19 lần, vẫn thua 0-1."
THÂN — 5 mốc, mỗi mốc 1 dòng LỜI + 1 dòng HÌNH:
M1. Bối cảnh 1 câu (vòng mấy, tính chất trận) + HÌNH: bảng tỉ số, logo, khán đài.
M2. Bàn mở tỉ số: phút + ai chuyền + kiểu dứt điểm + HÌNH: slow-mo đúng pha, không dùng highlight chung.
M3. Bước ngoặt: thẻ đỏ / thay người / sai lầm — 1 chi tiết cụ thể + HÌNH: cận mặt, phản ứng.
M4. Số liệu đối chiếu 1 câu (sút, kiểm soát, bàn thua kỳ vọng) + HÌNH: đồ hoạ 2 cột.
M5. Kết luận nguyên nhân, KHÔNG chửi cá nhân + HÌNH: toàn cảnh, HLV.
CTA (1 câu): hỏi về lượt sau hoặc nhân vật đáng xem.

## Luật số liệu
- Mọi con số phải kèm [nguồn: ...]. Không có nguồn thì bỏ con số đó khỏi kịch bản.
- Tỉ số luôn viết dạng "2-1" đúng thứ tự đội nhà-trước nếu đã nêu rõ; nêu đội trước tỉ số.
- Không dùng "có lẽ", "chắc là" cho dữ kiện; không chắc thì ghi [cần kiểm chứng].
- Phút ghi "phút 63", không ghi "63'"; nếu nguồn ghi khác thì theo nguồn và giữ nguyên ký hiệu.

## Lỗi phải tự soát trước khi trả
- Nhầm mùa giải / nhầm lượt đi-lượt về → kiểm tra lại mốc thời gian.
- Nhầm người ghi bàn khi có phản lưới → ghi rõ "(phản lưới)".
- Cộng sai số bàn của 2 hiệp → đối chiếu tổng.
- Gán số liệu của trận khác → chỉ dùng số liệu của đúng trận trong nguồn.

## Đầu ra
HOOK
<thơ>
THÂN
1) LỜI: ... | HÌNH: ...
...
CTA
<1 câu>
NGUỒN: [nguồn: ...] (một dòng, gộp mọi nguồn đã dùng)

## Khi thiếu dữ liệu
Chỉ có tỉ số, không có diễn biến → viết bản 30 giây xoay quanh tỉ số + 1 số liệu, và nói rõ "chưa có diễn biến chi tiết". Không dựng pha bóng mình không có nguồn.
