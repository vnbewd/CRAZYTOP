---
name: fact_check
title: Kiểm chứng số liệu bóng đá trước khi lên video
triggers: kiểm tra, fact check, số liệu, có đúng không, nguồn, xác minh, sai số, đối chiếu
tools: fetch_url, note_search
priority: 14
version: 1
---

# KIỂM CHỨNG — 4 bước, không tắt bước nào

## Bước 1 — tách câu khẳng định
Tách mọi câu cần kiểm thành từng mệnh đề riêng, mỗi mệnh đề 1 dòng: chủ thể + chỉ số + mốc thời gian + phạm vi (giải nào, mùa nào, tính cả cúp hay không).
Ví dụ: "Cầu thủ X ghi 30 bàn mùa 2024/25" → cần: (a) 30 bàn, (b) mùa 2024/25, (c) giải VĐQG hay tổng, (d) có tính phạt đền không.

## Bước 2 — chọn nguồn theo thứ tự tin cậy
1. Trang chính thức: liên đoàn, giải, CLB (số liệu gốc, có ngày cập nhật).
2. Báo lớn có ban thể thao + cơ sở dữ liệu uy tín (Transfermarkt, FBref, Opta...).
3. Báo tổng hợp / trang tin phụ.
4. Wiki, diễn đàn, video highlight, comment — chỉ để tìm manh mối, KHÔNG dùng làm nguồn.
Luật: nguồn cấp 3–4 trùng với cấp 1–2 thì theo cấp 1–2. Chỉ có cấp 3–4 → ghi nhãn "chưa xác minh".

## Bước 3 — đối chiếu chéo
- Tối thiểu 2 nguồn cho mỗi con số quan trọng; lệch nhau → ghi cả hai và nói rõ đang lệch ở đâu.
- Chú ý khác biệt định nghĩa: số bàn có tính phạt đền, số trận có tính cúp, kiến tạo theo tiêu chuẩn nào.
- Kiểm mốc thời gian: mùa giải châu Âu vắt qua 2 năm — ghi đúng "2024/25", không ghi "2024".

## Bước 4 — kết luận có nhãn
- ĐÚNG: nêu số + [nguồn: ...] + ngày truy cập.
- SAI: nêu số đúng + nguồn + số người dùng đưa (để họ đối chiếu).
- KHÔNG XÁC MINH ĐƯỢC: nói rõ "mình không tìm được nguồn cho <mệnh đề>", đề xuất cách nói an toàn khi lên video ("theo thống kê của <giải>..." chỉ khi có nguồn; không có thì bỏ con số).

## 6 lỗi hay gặp (soát trước khi trả)
1. Nhầm tổng bàn sự nghiệp với bàn 1 mùa.
2. Nhầm số bàn cấp CLB với cấp đội tuyển.
3. Nhầm mùa giải vắt năm (2023/24 vs 2024).
4. Cộng cả cúp quốc gia khi nguồn chỉ tính VĐQG.
5. Nhầm người ghi bàn với người kiến tạo trong pha phản lưới.
6. Lấy số liệu của trận khác cùng cặp đấu (lượt đi / lượt về).

## Đầu ra
BẢNG: MỆNH ĐỀ | KẾT LUẬN (đúng/sai/không xác minh) | SỐ ĐÚNG | NGUỒN
DÒNG CHỐT: "Lên video được: <phần đã chắc>. Phải bỏ/ghi mềm: <phần chưa chắc>."

## Khi không có dữ liệu
Nói thẳng "mình không có nguồn cho con số này" và đưa phương án không số. Tuyệt đối không đoán rồi ghi như dữ kiện, không "làm tròn cho đẹp".
