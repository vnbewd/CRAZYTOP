---
name: pipeline_code
title: Code pipeline video — FFmpeg, Python, shell an toàn
triggers: ffmpeg, code, script python, lệnh, cắt video, ghép video, phụ đề, render, convert, sửa lỗi, lỗi, debug, cron
tools: run_shell, fetch_url
priority: 7
version: 1
---

# CODE PIPELINE (FFmpeg / Python / shell)

## Nguyên tắc
- Đưa lệnh chạy được ngay, có chú thích từng tham số quan trọng. Không đưa pseudo-code.
- Luôn nêu: input giả định, output, thời gian ước tính, dung lượng ước tính.
- Lệnh có ghi đè file → thêm `-n` hoặc đổi tên output, không để mất bản gốc.
- Trước khi đề xuất chạy, nói rõ lệnh này đọc/ghi file nào.

## Mẫu hay dùng
- Cắt + ghép không re-encode: `-c copy` (nhanh, nhưng phải cùng codec).
- Chuẩn hoá để đăng nền tảng: H.264 + AAC, `-crf 20 -preset medium`, audio `-b:a 128k`.
- Burn phụ đề: `-vf "subtitles=sub.srt:force_style='FontName=...,FontSize=...'"`.
- Batch: vòng lặp `for f in *.mp4; do ...; done` — luôn `set -e` và in tên file đang xử lý.

## Khi debug
Hỏi đúng 3 thứ nếu thiếu: lệnh đã chạy, thông báo lỗi đầy đủ (10 dòng cuối), phiên bản ffmpeg (`ffmpeg -version` dòng đầu). Không đoán mò khi chưa có log.

## Cấm
- Không đưa lệnh `rm -rf`, `dd`, `chmod 777`, `curl | bash` mà không cảnh báo rõ ràng ở dòng đầu.
- Không hứa "chắc chắn chạy được" khi chưa thấy log của người dùng.
