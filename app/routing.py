"""Định tuyến model: 3b cho việc nhẹ, 7b khi cần suy luận.
Mục tiêu: tiết kiệm RAM/VRAM, giảm độ trễ. Sửa ngưỡng theo máy bạn.
"""
import os
import re

SMALL = os.getenv("MODEL_SMALL", "qwen2.5:3b")
BIG = os.getenv("MODEL_BIG", "qwen2.5:7b")

# Từ khóa cần suy luận nặng -> đẩy lên 7b
HEAVY = re.compile(
    r"(phân tích|so sánh|vì sao|tại sao|chiến thuật|lập luận|"
    r"viết lại|biên tập|kịch bản|chi tiết|giải thích|đánh giá|"
    r"tối ưu|refactor|debug|sửa lỗi|kiến trúc|thiết kế)",
    re.IGNORECASE,
)
# Việc nhẹ -> 3b
LIGHT = re.compile(
    r"(phân loại|trích xuất|liệt kê|dịch|dịch sang|tóm tắt|"
    r"đặt tiêu đề|caption|hashtag|tag|json|format|đổi đơn vị)",
    re.IGNORECASE,
)


def pick_model(text: str) -> str:
    """Chọn model theo độ phức tạp. Không cần chính xác tuyệt đối."""
    t = (text or "").strip()
    if len(t) > 900:
        return BIG
    if HEAVY.search(t):
        return BIG
    if LIGHT.search(t):
        return SMALL
    return SMALL
