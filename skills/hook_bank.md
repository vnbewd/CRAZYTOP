---
name: hook_bank
title: Ngân hàng hook 0–7 giây cho video ngắn
triggers: hook, giật tít, 3 giây đầu, câu mở, giữ chân, tụt view, mất view
tools: fetch_url, video_info
priority: 12
version: 1
---

# HOOK 0–7 GIÂY — chọn mẫu, không nghĩ từ đầu

## Luật cứng
- Hook ≤ 25 từ, đọc hết trong ≤ 7 giây. Câu 1 phải đứng một mình được.
- Câu 1 chứa một trong hai thứ: con số cụ thể, hoặc mâu thuẫn. Không chứa lời chào.
- Cấm mở bằng: "Hôm nay chúng ta sẽ...", "Xin chào các bạn...", "Trong video này...", "Cùng tìm hiểu...".
- Không dùng từ sáo: đỉnh cao, quá khủng, không thể tin nổi, sốc, chấn động. Thay bằng số.
- Số trong hook phải có thật (tool hoặc người dùng đưa). Không có thì dùng hook không số.

## 15 mẫu — chọn theo loại nội dung
SỐ LIỆU (thống kê, phong độ)
1. "<Con số> — và đó là lý do <đối tượng> không còn <hành vi>."
2. "Chỉ <con số> phút, <đối tượng> đã <kết quả bất ngờ>."
3. "<Đối tượng> giảm <X>% <chỉ số> trong <khoảng thời gian>. Không phải do chấn thương."

MÂU THUẪN (drama, chuyển nhượng)
4. "<Đội A> thắng, nhưng <chỉ số> lại nói ngược lại."
5. "HLV nói <A>. Băng ghế dự bị nói <B>."
6. "<Đối tượng> chơi hay nhất trận — và bị thay ra ở phút <N>."

ĐỐI CHIẾU (so sánh, lịch sử)
7. "<A> năm <X> và năm nay: cùng người, khác hẳn một con số."
8. "Nếu <điều kiện> xảy ra, <đối tượng> sẽ <kết quả> — lần đầu sau <N> năm."

CÂU HỎI NGƯỢC (phân tích)
9. "Tại sao <đối tượng> đá tệ hơn mùa trước dù đội hình mạnh hơn?"
10. "Ai là người thật sự quyết định <trận/phiên chuyển nhượng> này?"
11. "<Đối tượng> mất <X>. Ai thay được — và cái giá là gì?"

TRỰC TIẾP (tin nóng, highlight)
12. "Phút <N>: <hành động> — và bàn thắng bắt đầu từ <chi tiết nhỏ>."
13. "<Đối tượng> vừa <hành động>. <Con số> nói đây không phải may mắn."

ĐỒNG THUẬN NGƯỜI XEM (comment-bait)
14. "Bạn có nhớ <tình huống>? <Con số> hôm nay khiến nó khác hẳn."
15. "Nếu bạn chọn <A> thay vì <B>, <kết quả> — đúng hay sai?"

## Quy trình 4 bước
1. Chốt 1 thông điệp duy nhất của video (1 câu).
2. Chọn nhóm mẫu khớp loại nội dung.
3. Viết 3 hook khác nhóm, không khác ý.
4. Tự loại: hook phải giải thích mới hiểu → bỏ; đọc lên đã thấy số → giữ.

## Đầu ra
Đúng 3 hook + 1 dòng lý do, không thêm lời dẫn:
1) <hook> — <nhóm> — <vì sao giữ>
2) ...
3) ...
CHỐT: <số thứ tự> vì <lý do 1 câu, gắn với người xem>

## Khi thiếu dữ liệu
Không có số thật → chỉ dùng mẫu 9–15 (không cần số); buộc phải nhắc số thì ghi "[số cần kiểm chứng]". Không tự chế số để hook mạnh hơn.
