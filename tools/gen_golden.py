# -*- coding: utf-8 -*-
"""tools/gen_golden.py — sinh bộ đề eval `training/golden_set.jsonl` (~200 đề).

Vì sao cần: 19 đề hiện tại quá ít. Chấm 19 đề thì 1 đề hỏng = lệch 5 điểm, không
phân biệt được "model tốt hơn" với "may mắn". Bộ 200 đề chia đều 8 loại việc ×
3 ngôn ngữ (vi / en / zh) thì mới thấy model yếu ở đâu.

Bộ đề là DỮ LIỆU, không phải code chạy trong lúc chat. Sinh bằng template + chủ đề
để không phải gõ tay 200 dòng, nhưng vẫn kiểm từng mục:

  1. `id` không trùng, `prompt` không gần trùng (simhash, Hamming ≥ 4).
  2. `needs` hợp lệ: `re:` phải compile được; không có marker rỗng.
  3. `min_words` < `max_words` (nếu có cả hai), ngôn ngữ zh không đặt min_words
     (tiếng Trung không có khoảng trắng → đếm từ bằng split() là vô nghĩa).
  4. TỰ CHẤM: sinh 1 câu trả lời mẫu đúng khuôn cho từng đề rồi chấm bằng đúng
     luật của `autotrain.py score_item` → phải 100/100. Nếu đề nào không thể đạt
     100 bằng câu trả lời mẫu thì đề đó viết sai, không phải model dở.
  5. Câu trả lời rác ("ok") phải < 100 → đề có tác dụng phân biệt.

Chạy:
    python3 tools/gen_golden.py            # sinh + kiểm + ghi đè golden_set.jsonl
    python3 tools/gen_golden.py --check    # chỉ kiểm file đang có
    python3 tools/gen_golden.py --count    # xem phân bố

Trước khi ghi đè, bản cũ được copy sang `training/golden_set.v1.jsonl` (1 lần).
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import unicodedata
from collections import Counter
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core import turnlog  # noqa: E402

GOLDEN = ROOT / "training" / "golden_set.jsonl"
BACKUP_V1 = ROOT / "training" / "golden_set.v1.jsonl"

BANNED_OPENINGS = (
    "chắc chắn rồi", "câu hỏi hay", "tất nhiên rồi", "dưới đây là", "đây là kết quả",
    "certainly", "of course", "great question", "here is the", "here's the", "sure,",
)


def unaccent(text: str) -> str:
    s = (text or "").replace("đ", "d").replace("Đ", "D")
    s = unicodedata.normalize("NFD", s)
    return "".join(c for c in s if unicodedata.category(c) != "Mn")


def unaccent_lower(text: str) -> str:
    return unaccent((text or "").lower())


# ------------------------------------------------------------------ chủ đề

TOPICS: dict[str, dict[str, list[str]]] = {
    "video_script": {
        "vi": [
            "pha sút phạt của Ronaldo năm 2018", "màn lội ngược dòng 3-2 của đội tuyển Việt Nam",
            "thủ môn bắt penalty ở phút 90+4", "chiến thuật pressing của HLV mùa này",
            "thương vụ chuyển nhượng gây tranh cãi", "cầu thủ 19 tuổi đang lên giá",
            "trận derby có 3 thẻ đỏ", "pha phản công 3 đánh 2 ở hiệp hai",
            "VAR từ chối bàn thắng phút cuối", "hat-trick nhanh nhất mùa giải",
            "vì sao tiền vệ trụ quan trọng hơn người ta tưởng", "một đội bóng đổi HLV giữa mùa",
        ],
        "en": [
            "a 92nd-minute goalkeeper save", "a 3-2 comeback in the cup final",
            "a controversial VAR call in stoppage time", "why a holding midfielder matters",
            "the most expensive transfer of the window", "a 19-year-old striker's breakout game",
            "a derby with three red cards", "a 3-on-2 counter-attack finish",
            "the fastest hat-trick of the season", "a manager sacked mid-season",
        ],
        "zh": [
            "2018年那脚任意球", "三比二逆转的杯赛决赛", "补时阶段被VAR取消的进球",
            "为什么后腰比想象中重要", "本赛季最贵的转会", "19岁前锋的爆发战",
            "一场出了三张红牌的同城德比", "三打二的反击怎么打",
            "本赛季最快的帽子戏法", "中途换帅之后的变化",
        ],
    },
    "title_hook": {
        "vi": [
            "màn trình diễn của thủ môn tối qua", "pha bỏ lỡ khó tin ở phút 88",
            "chuyển nhượng bom tấn mùa đông", "cầu thủ trẻ được gọi lên đội tuyển",
            "trận derby cuối tuần", "HLV mới và áp lực 3 trận đầu",
            "video phân tích chỉ số xG", "highlight hat-trick 12 phút",
            "vì sao đội này thua 4 trận liên tiếp", "một pha bóng gây tranh cãi trên VAR",
        ],
        "en": [
            "a goalkeeper masterclass last night", "an unbelievable miss at minute 88",
            "the biggest January transfer", "a teenager called up to the national team",
            "this weekend's derby", "a new manager under pressure",
            "an xG breakdown video", "a 12-minute hat-trick highlight",
            "why this team lost four in a row", "a VAR call nobody agrees on",
        ],
        "zh": [
            "昨晚门将的表现", "第88分钟那次不可思议的射门", "冬窗最贵的一笔转会",
            "被召进国家队的年轻人", "周末的同城德比", "新主帅的三场考验",
            "xG数据拆解视频", "12分钟帽子戏法集锦", "这支球队为什么四连败", "那次争议VAR判罚",
        ],
    },
    "caption_social": {
        "vi": [
            "video highlight trận tối qua", "clip phỏng vấn HLV sau trận",
            "pha cứu thua bằng chân", "bàn thắng phút 90+3",
            "video phân tích chuyển nhượng", "clip hậu trường buổi tập",
            "màn ra mắt của tân binh", "trận đấu có 5 bàn",
            "video so sánh hai tiền đạo", "clip tổng hợp sai lầm hàng thủ",
        ],
        "en": [
            "last night's highlight reel", "the post-match manager interview",
            "a save with the trailing foot", "a 90+3 winner",
            "a transfer analysis video", "training ground behind the scenes",
            "a new signing's debut", "a five-goal game",
            "a two-striker comparison video", "a defensive errors compilation",
        ],
        "zh": [
            "昨晚的集锦视频", "赛后主帅采访片段", "用脚挡出的那次扑救",
            "第90+3分钟的绝杀", "转会分析视频", "训练场幕后花絮",
            "新援首秀", "一场进了五个球的比赛", "两名前锋的对比视频", "后防失误合集",
        ],
    },
    "football_stats": {
        "vi": [
            "trận đội A gặp đội B vòng 12", "màn so sánh hai tiền đạo mùa này",
            "thống kê phòng ngự của đội đầu bảng", "chỉ số xG trận derby",
            "phong độ 5 trận gần nhất của đội khách", "thành tích sân nhà của đội này",
            "so sánh kiến tạo của hai tiền vệ", "tỉ lệ thắng sau khi dẫn bàn",
        ],
        "en": [
            "matchday 12: team A vs team B", "a two-striker comparison this season",
            "the league leaders' defensive numbers", "the derby xG numbers",
            "the away side's last five games", "this team's home record",
            "two midfielders' assist numbers", "win rate after scoring first",
        ],
        "zh": [
            "第12轮A队对B队", "本赛季两名前锋的对比", "榜首球队的防守数据",
            "德比战的xG数据", "客队最近五场的状态", "这支球队的主场战绩",
            "两名中场的助攻对比", "先进球后的胜率",
        ],
    },
    "research_brief": {
        "vi": [
            "một bài phân tích về pressing cao", "tài liệu về lịch sử Champions League",
            "báo cáo về chi phí vận hành sân vận động", "bài viết về tuyển trẻ của một CLB",
            "nghiên cứu về chấn thương cơ đùi", "bài phân tích số liệu khán giả",
            "tài liệu hướng dẫn quay video bằng điện thoại", "báo cáo về bản quyền hình ảnh thể thao",
            "bài viết về chiến thuật phòng ngự khối thấp", "tài liệu về dinh dưỡng cầu thủ",
        ],
        "en": [
            "an analysis piece on high pressing", "a document on Champions League history",
            "a report on stadium operating costs", "an article on a club's academy",
            "a study on hamstring injuries", "an analysis of audience data",
            "a guide to shooting video on a phone", "a report on sports image rights",
            "an article on low-block defending", "a document on player nutrition",
        ],
        "zh": [
            "一篇关于高位逼抢的分析", "一份欧冠历史的资料", "一份球场运营成本报告",
            "一篇关于俱乐部青训的文章", "一份腿筋伤病研究", "一份观众数据分析",
            "一份手机拍摄教程", "一份体育图片版权报告", "一篇关于低位防守的文章", "一份球员营养资料",
        ],
    },
    "qa_summary": {
        "vi": [
            "pressing cao là gì và vì sao nó tốn sức", "xG là gì và đọc thế nào",
            "vì sao đội bóng đá 3 hậu vệ", "luật việt vị mới khác gì",
            "vai trò của tiền vệ trụ", "vì sao cầu thủ hay bị chuột rút phút cuối",
            "kèm người trong vòng cấm hoạt động ra sao", "đá phạt góc ngắn có lợi gì",
            "VAR kiểm tra những gì", "vì sao thủ môn phải biết chơi chân",
        ],
        "en": [
            "what high pressing is and why it drains energy", "what xG means and how to read it",
            "why teams play with three at the back", "how the new offside rule works",
            "what a holding midfielder actually does", "why players cramp late in games",
            "how man-marking in the box works", "why short corners are useful",
            "what VAR can and cannot review", "why keepers need to be good with their feet",
        ],
        "zh": [
            "什么是高位逼抢，为什么费体力", "xG是什么，怎么读", "为什么用三中卫",
            "新的越位规则改了什么", "后腰到底干什么", "球员为什么在最后阶段抽筋",
            "禁区里盯人怎么运作", "短角球有什么好处", "VAR能看什么不能看什么", "门将为什么要会脚下球",
        ],
    },
    "pipeline_code": {
        "vi": [
            "cắt đoạn 0:20 đến 0:50 và thêm phụ đề", "ghép 3 đoạn từ 3 file mp4",
            "chuẩn hoá video để đăng nền tảng", "tách âm thanh ra mp3",
            "tạo thumbnail từ giây thứ 5", "nén video cho nhẹ hơn một nửa",
            "thêm logo góc phải dưới", "đổi video sang 9:16",
            "burn phụ đề font Việt", "batch xử lý cả thư mục",
        ],
        "en": [
            "trim 0:20 to 0:50 and burn subtitles", "concatenate three mp4 clips",
            "normalise a video for platform upload", "extract audio to mp3",
            "grab a thumbnail at second 5", "compress a video to half the size",
            "add a corner logo", "convert to 9:16",
            "burn Vietnamese subtitles", "batch-process a whole folder",
        ],
        "zh": [
            "从0:20剪到0:50并压入字幕", "把三段mp4拼接起来", "把视频规范成平台上传格式",
            "提取音频成mp3", "在第5秒截一张封面", "把视频压到一半大小",
            "在右下角加logo", "转成9:16竖屏", "压入中文字幕", "批量处理整个目录",
        ],
    },
    "translate": {
        "vi": [
            ("Cầu thủ chạy 11.2 km mỗi trận và thắng 68% các pha tranh chấp tay đôi.", "11.2"),
            ("Đội nhà dẫn 2-1 đến phút 90 rồi bị gỡ hoà ở phút bù giờ thứ tư.", "2-1"),
            ("Thủ môn cản phá 6 trong 7 cú sút trúng đích, giữ sạch lưới lần thứ ba liên tiếp.", "6"),
            ("HLV xác nhận tiền đạo chủ lực nghỉ 3 tuần vì chấn thương cơ đùi.", "3"),
            ("Đội bóng kiểm soát bóng 62% nhưng chỉ có 2 cú sút trúng đích.", "62"),
        ],
        "en": [
            ("The midfielder covered 12.4 km and won 71% of his duels.", "12.4"),
            ("They led 2-0 at half-time and conceded twice after the 85th minute.", "2-0"),
            ("The keeper saved 5 of 6 shots on target for his fourth clean sheet.", "5"),
            ("The club confirmed the striker is out for 4 weeks with a hamstring injury.", "4"),
            ("Possession was 58% but only three shots were on target.", "58"),
        ],
        "zh": [
            ("这名中场跑动12.4公里，赢下71%的对抗。", "12.4"),
            ("他们半场2-0领先，却在第85分钟后连丢两球。", "2-0"),
            ("门将扑出6次射正中的5次，连续第四场零封。", "5"),
            ("俱乐部确认前锋因腿筋伤势缺席4周，本赛季已出场21次。", "4"),
            ("控球率58%，但只有三脚射正。", "58"),
        ],
    },
}

# Bổ sung chủ đề để mỗi ô (việc × ngôn ngữ) có đủ số đề, không lặp câu hỏi.
EXTRA_TOPICS = {
    "video_script": {
        "vi": ["trận đấu bị hoãn vì mưa lớn", "cầu thủ ghi bàn rồi xin lỗi CĐV đội cũ"],
    },
    "title_hook": {
        "vi": ["pha bắt bóng bằng một tay", "trận thua 0-4 trên sân nhà", "bản hợp đồng mượn người"],
    },
    "caption_social": {
        "vi": ["clip ăn mừng trong phòng thay đồ", "pha bỏ bóng đáng trách",
               "video tổng hợp bàn thắng tuần", "buổi ký hợp đồng của tân binh"],
    },
    "football_stats": {
        "vi": ["hiệu suất sút xa của hai đội", "số lần giữ bóng của tiền vệ trụ",
               "thành tích đối đầu 5 năm gần đây", "chỉ số chuyền dài chính xác",
               "số bàn thua từ tình huống cố định"],
        "en": ["the two teams' shooting from distance"],
    },
    "research_brief": {
        "vi": ["báo cáo về chi phí chuyển nhượng", "tài liệu về luật công bằng tài chính"],
    },
    "qa_summary": {
        "vi": ["vì sao đội bóng đá thấp hơn khi thiếu tiền vệ trụ", "làm sao đọc biểu đồ nhiệt",
               "vì sao đá phạt góc ngắn lại khó chống", "thủ môn lao ra có rủi ro gì"],
        "en": ["why teams drop deeper when the holding midfielder is out"],
    },
    "pipeline_code": {
        "vi": ["ghép phụ đề srt vào nhiều file cùng lúc", "cắt 5 clip 10 giây từ một video dài",
               "chuẩn hoá âm lượng hai file trước khi ghép"],
    },
    "translate": {
        "vi": [
            ("Đội trưởng nhận thẻ vàng thứ hai ở phút 78 và bị truất quyền thi đấu.", "78"),
            ("Tiền vệ trụ chuyền chính xác 94% trong 90 phút, nhiều nhất trận.", "94"),
            ("Hai đội hoà 1-1, mỗi bên một lần sút trúng cột dọc.", "1-1"),
            ("Cầu thủ vào sân thay người ghi bàn quyết định ở phút 90+3.", "90+3"),
            ("Đội khách giữ sạch lưới 6 trận liên tiếp, thắng 4 trong đó.", "6"),
            ("HLV cho biết đội nghỉ 2 ngày trước trận lượt về, và có 9 cầu thủ đã đủ thể lực.", "2"),
        ],
        "en": [
            ("The captain was sent off after a second yellow in the 78th minute.", "78"),
            ("The defensive midfielder completed 94% of his passes over 90 minutes.", "94"),
        ],
    },
}
for _task, _per_lang in EXTRA_TOPICS.items():
    for _lang, _items in _per_lang.items():
        TOPICS[_task][_lang].extend(_items)


# ------------------------------------------------------------------ mẫu câu hỏi

V = "vi"
E = "en"
Z = "zh"

VARIANTS: dict[str, dict[str, list[dict[str, Any]]]] = {
    "video_script": {
        V: [
            {"tpl": "Viết kịch bản video 60 giây về {topic}, hướng tới người xem Việt Nam.", "needs": ["HOOK", "THÂN", "CTA", "HÌNH"], "min_words": 70},
            {"tpl": "Viết kịch bản {n} giây kể lại {topic}, có beat rõ ràng để dựng.", "needs": ["HOOK", "THÂN", "CTA", "LỜI"], "min_words": 60},
            {"tpl": "Kịch bản shorts {n} giây giải thích {topic}, phải có một con số cụ thể.", "needs": ["HOOK", "THÂN", "CTA"], "min_words": 50, "needs_numbers": True},
            {"tpl": "Viết kịch bản {n} giây cho {topic}, mỗi beat ghi rõ hình ảnh cần dựng, không dùng chữ 'highlight'.", "needs": ["HOOK", "THÂN", "HÌNH", "CHỮ"], "min_words": 65},
            {"tpl": "Viết lại kịch bản về {topic} cho gọn 30%, vẫn đủ 3 beat và CTA.", "needs": ["HOOK", "THÂN", "CTA"], "min_words": 55},
            {"tpl": "Kịch bản {n} giây về {topic}, mở bài bằng mâu thuẫn, tuyệt đối không chào hỏi.", "needs": ["HOOK", "THÂN", "CTA"], "min_words": 55},
            {"tpl": "Cho mình kịch bản {n} giây phân tích {topic}, số liệu nào cũng phải ghi nguồn.", "needs": ["HOOK", "THÂN", "CTA"], "min_words": 65},
            {"tpl": "Kịch bản video dọc {n} giây về {topic}, CTA hỏi một câu để tạo comment.", "needs": ["HOOK", "THÂN", "CTA"], "min_words": 55},
        ],
        E: [
            {"tpl": "Write a 60-second script about {topic}, for a football channel.", "needs": ["HOOK", "THÂN", "CTA"], "min_words": 60},
            {"tpl": "Write a {n}-second short script explaining {topic} with one concrete number.", "needs": ["HOOK", "THÂN", "CTA"], "min_words": 50, "needs_numbers": True},
            {"tpl": "Give me a {n}-second vertical script on {topic}; every beat needs a concrete visual, no generic 'highlight'.", "needs": ["HOOK", "THÂN", "HÌNH"], "min_words": 60},
            {"tpl": "Rewrite a script about {topic} 30% shorter but keep all three beats and the CTA.", "needs": ["HOOK", "THÂN", "CTA"], "min_words": 55},
            {"tpl": "Write a {n}-second script about {topic}; open with a contradiction, no greeting.", "needs": ["HOOK", "THÂN", "CTA"], "min_words": 55},
            {"tpl": "Write a {n}-second analysis script on {topic}; every stat must cite a source.", "needs": ["HOOK", "THÂN", "CTA"], "min_words": 60},
            {"tpl": "Script a {n}-second recap of {topic}; each beat needs a line and a visual.", "needs": ["HOOK", "THÂN", "LỜI", "HÌNH"], "min_words": 60},
        ],
        Z: [
            {"tpl": "为{topic}写一个60秒短视频脚本，面向中文观众。", "needs": [], "max_words": 900},
            {"tpl": "写一个{n}秒的竖屏脚本，讲清{topic}，开头要有钩子。", "needs": [], "max_words": 800},
            {"tpl": "把{topic}写成{n}秒脚本，每个节拍都要给具体画面建议。", "needs": [], "max_words": 800},
            {"tpl": "关于{topic}，写{n}秒脚本，结尾提一个问题引导评论，并且出现一个具体数字。", "needs": [], "max_words": 800, "needs_numbers": True},
        ],
    },
    "title_hook": {
        V: [
            {"tpl": "Cho mình 3 hook cho video về {topic}, kèm lý do chọn.", "needs": ["1)", "2)", "3)", "CHỐT"], "min_words": 30, "max_words": 300},
            {"tpl": "Viết 3 tiêu đề YouTube cho video {topic}, mỗi cái kèm 1 dòng lý do.", "needs": ["1)", "2)", "3)"], "min_words": 25},
            {"tpl": "Cho 5 hook dưới 7 giây cho {topic}, ít nhất hai hook phải có số.", "needs": ["1)", "2)", "3)"], "min_words": 30, "needs_numbers": True},
            {"tpl": "Làm gói SEO cho video {topic}: tiêu đề dưới 60 ký tự, mô tả 3 dòng, 5 hashtag.", "needs": ["#"], "min_words": 35, "max_hashtags": 12},
            {"tpl": "Chữ trên thumbnail cho video {topic}: 3 phương án dưới 4 từ, kèm gợi ý bố cục.", "needs": ["1)", "2)", "3)"], "min_words": 20},
            {"tpl": "Tiêu đề '{bad_title}' có gì sai (độ dài, từ khoá, hứa quá) và sửa lại thế nào?", "needs": ["sửa"], "min_words": 25},
            {"tpl": "Cho 3 hook cho {topic}: một hook dùng số, một dùng mâu thuẫn, một dùng câu hỏi.", "needs": ["1)", "2)", "3)", "CHỐT"], "min_words": 30},
        ],
        E: [
            {"tpl": "Give me 3 hooks for a video about {topic}, each with a one-line reason.", "needs": ["1)", "2)", "3)"], "min_words": 25},
            {"tpl": "Write 3 YouTube titles under 60 characters for {topic}; keyword in the first five words.", "needs": ["1)", "2)", "3)"], "min_words": 25},
            {"tpl": "Write a thumbnail text pack for {topic}: 3 options, max 4 words each.", "needs": ["1)", "2)", "3)"], "min_words": 15},
            {"tpl": "Build an SEO pack for {topic}: title, 3-line description, 5 hashtags.", "needs": ["#"], "min_words": 35, "max_hashtags": 12},
            {"tpl": "Give me 5 hooks under seven seconds for {topic}; at least two must contain a number.", "needs": ["1)", "2)", "3)"], "min_words": 25, "needs_numbers": True},
            {"tpl": "What is wrong with this title '{bad_title}' and how do you fix it?", "needs": ["fix"], "min_words": 25},
        ],
        Z: [
            {"tpl": "给{topic}想3个开头钩子，每个附一句理由。", "needs": [], "max_words": 500},
            {"tpl": "为{topic}写3个60字以内的标题，关键词放在前五个字里。", "needs": [], "max_words": 400},
            {"tpl": "给{topic}写3条封面文字，每条不超过4个字，并说明排版。", "needs": [], "max_words": 300},
            {"tpl": "为{topic}做一份SEO包：标题、三行简介、5个话题标签，标签要带#。", "needs": ["#"], "max_words": 500},
        ],
    },
    "caption_social": {
        V: [
            {"tpl": "Viết caption đăng {topic} cho cả Facebook, TikTok và YouTube, kèm hashtag.", "needs": ["[FB]", "[TikTok]", "[YouTube]", "#"], "min_words": 50, "max_hashtags": 30},
            {"tpl": "Viết caption Facebook cho {topic}, có câu hỏi cuối bài và hashtag chủ đề.", "needs": ["#"], "min_words": 30, "max_hashtags": 15},
            {"tpl": "Viết 3 caption khác giọng cho {topic}: trung tính / hài nhẹ / phân tích.", "needs": ["1)", "2)", "3)"], "min_words": 45},
            {"tpl": "Caption TikTok cho {topic}: 1-2 câu cụt, có từ khoá tìm kiếm, 4-6 hashtag.", "needs": ["#"], "min_words": 20, "max_hashtags": 8},
            {"tpl": "Mô tả YouTube cho video {topic}: 3 dòng đầu có từ khoá, sau đó 3 gạch đầu dòng, cuối là CTA.", "needs": ["re:^[-•*] "], "min_words": 45},
            {"tpl": "Viết caption cho fan cũ về {topic}, giọng thân, không dùng từ sáo, cuối bài hỏi một câu.", "needs": ["?"], "min_words": 30},
        ],
        E: [
            {"tpl": "Write a caption pack for {topic}: Facebook, TikTok and YouTube, with hashtags.", "needs": ["[FB]", "[TikTok]", "[YouTube]", "#"], "min_words": 45, "max_hashtags": 30},
            {"tpl": "Write a Facebook caption for {topic} with a question at the end and topic hashtags.", "needs": ["#"], "min_words": 30, "max_hashtags": 15},
            {"tpl": "Write 3 captions for {topic} in different tones: neutral / light humour / analytical.", "needs": ["1)", "2)", "3)"], "min_words": 45},
            {"tpl": "Write a TikTok caption for {topic}: 1-2 short sentences, search keyword, 4-6 hashtags.", "needs": ["#"], "min_words": 20, "max_hashtags": 8},
            {"tpl": "Write a YouTube description for {topic}: keyword in the first 3 lines, then 3 bullets, then one CTA.", "needs": ["re:^[-•*] "], "min_words": 45},
        ],
        Z: [
            {"tpl": "给{topic}写一套文案：Facebook、TikTok、YouTube各一条，都要带话题标签。", "needs": ["#"], "max_words": 600},
            {"tpl": "给{topic}写一条Facebook文案，结尾提一个问题，带3到5个话题标签。", "needs": ["#"], "max_words": 400},
            {"tpl": "给{topic}写三种语气的文案：中性、轻松、分析。", "needs": [], "max_words": 600},
            {"tpl": "给{topic}写TikTok文案：一两句短句，带搜索词和4到6个话题标签。", "needs": ["#"], "max_words": 300},
        ],
    },
    "football_stats": {
        V: [
            {"tpl": "Thống kê trận vừa rồi: đội A kiểm soát {p}%, sút {s} lần, {on} lần trúng đích, {g} bàn. Tóm tắt bằng số liệu.", "needs": ["sút"], "min_words": 30, "needs_numbers": True},
            {"tpl": "{topic}: A {m1} trận {g1} bàn {a1} kiến tạo, B {m2} trận {g2} bàn {a2} kiến tạo. So sánh hai tiền đạo và nêu điểm hơn kém.", "needs": ["bàn"], "min_words": 35, "needs_numbers": True},
            {"tpl": "Cho mình {topic} bằng 5 gạch đầu dòng, con số nào cũng phải ghi nguồn.", "needs": ["re:^[-•*] ", "nguồn"], "min_words": 35},
            {"tpl": "Kiểm tra giúp số liệu của {topic}: A ghi {g} bàn mùa này — tính cả cúp hay chỉ VĐQG? Nếu không rõ thì nói không rõ.", "needs": ["nguồn"], "min_words": 35},
            {"tpl": "So sánh xG trong {topic}: đội nhà {x1}, đội khách {x2}. Nói rõ số này lấy từ đâu.", "needs_numbers": True, "min_words": 30},
            {"tpl": "Tóm tắt {topic} cho người mới: 3 chỉ số quan trọng nhất và nghĩa của từng cái.", "needs": ["chỉ số"], "min_words": 40},
        ],
        E: [
            {"tpl": "Stats from the match: {p}% possession, {s} shots, {on} on target, {g} goals. Summarise with the numbers.", "needs": ["shots"], "min_words": 30, "needs_numbers": True},
            {"tpl": "Compare the two strikers in {topic}: A 30 games 18 goals 5 assists, B 28 games 15 goals 9 assists. Say who is ahead and why.", "needs": ["goals"], "min_words": 35, "needs_numbers": True},
            {"tpl": "Give me {topic} as 5 bullets; every number needs a source.", "needs": ["re:^[-•*] ", "source"], "min_words": 30},
            {"tpl": "Check this claim about {topic}: the striker scored 30 goals this season — does that include cups? If unclear, say unclear.", "needs": ["source"], "min_words": 35},
            {"tpl": "Compare the xG in {topic}: home {x1}, away {x2}. Say where the numbers come from.", "needs_numbers": True, "min_words": 30},
            {"tpl": "Explain {topic} to a beginner: the three numbers that matter and what each one means.", "needs": ["re:\\d"], "min_words": 40},
        ],
        Z: [
            {"tpl": "这场比赛的统计：控球率{p}%，射门{s}次，射正{on}次，进{g}球。用数据总结一下。", "needs_numbers": True, "max_words": 500},
            {"tpl": "对比{topic}的两名前锋：A出场30次18球5助攻，B出场28次15球9助攻，说清谁更强。", "needs_numbers": True, "max_words": 500},
            {"tpl": "把{topic}写成5条要点，每个数字都要注明来源。", "needs_numbers": True, "max_words": 500},
        ],
    },
    "research_brief": {
        V: [
            {"tpl": "Tóm tắt giúp mình {topic}: 4 ý chính và phần dùng được gì cho kênh.", "needs": ["TÓM TẮT"], "min_words": 40},
            {"tpl": "Bóc tách {topic} thành các ý gạch đầu dòng để dùng cho video.", "needs": ["re:^[-•*] "], "min_words": 35},
            {"tpl": "Đọc {topic} và cho mình brief 5 phần: tóm tắt, 5 điểm đáng dùng, số liệu, góc video, thiếu gì.", "needs": ["TÓM TẮT"], "min_words": 50},
            {"tpl": "Từ {topic}, rút ra 3 dữ kiện và 2 góc khai thác cho video ngắn.", "needs": ["re:\\d"], "min_words": 35},
            {"tpl": "{topic} có số liệu mâu thuẫn — chỉ ra chỗ lệch và cách nói an toàn khi lên video.", "needs": ["nguồn"], "min_words": 40},
        ],
        E: [
            {"tpl": "Summarise {topic} for me: four main points plus what the channel can use.", "needs": [], "min_words": 40},
            {"tpl": "Break {topic} into bullet points we can use for a video.", "needs": ["re:^[-•*] "], "min_words": 35},
            {"tpl": "Read {topic} and give a five-part brief: summary, 5 usable points, numbers, video angles, gaps.", "needs": [], "min_words": 45},
            {"tpl": "From {topic}, pull out 3 hard facts and 2 angles for a short video.", "needs": ["re:\\d"], "min_words": 30},
        ],
        Z: [
            {"tpl": "帮我总结{topic}：四个要点，再说说频道能怎么用。", "needs_numbers": False, "max_words": 700},
            {"tpl": "把{topic}拆成可以直接做视频的要点，用列表写。", "needs": [], "max_words": 700},
            {"tpl": "读{topic}，给我五部分简报：总结、可用点、数据、视频角度、缺什么。", "needs": [], "max_words": 800},
        ],
    },
    "qa_summary": {
        V: [
            {"tpl": "Giải thích ngắn gọn cho người mới: {topic}?", "needs": ["re:\\d|vì|do"], "min_words": 45},
            {"tpl": "Cho mình hiểu {topic} trong 5 câu, có ví dụ cụ thể.", "needs": ["ví dụ"], "min_words": 45},
            {"tpl": "Giải thích {topic} cho người mới, so sánh với một khái niệm họ đã biết.", "needs": ["so sánh"], "min_words": 45},
            {"tpl": "{topic} — giải thích trong 3 gạch đầu dòng, mỗi dòng một ý.", "needs": ["re:^[-•*] "], "min_words": 40},
            {"tpl": "Người mới hỏi: {topic}. Trả lời dễ hiểu, đừng dùng thuật ngữ khó.", "needs": ["dễ hiểu"], "min_words": 40},
        ],
        E: [
            {"tpl": "Explain for a beginner: {topic}?", "needs": ["re:\\d|because|since"], "min_words": 45},
            {"tpl": "Help me understand {topic} in five sentences, with one concrete example.", "needs": ["example"], "min_words": 45},
            {"tpl": "Explain {topic} by comparing it to something a new fan already knows.", "needs": ["compare"], "min_words": 45},
            {"tpl": "{topic} — explain in three bullets, one idea per bullet.", "needs": ["re:^[-•*] "], "min_words": 40},
        ],
        Z: [
            {"tpl": "用简单的话解释{topic}。", "needs": [], "max_words": 600},
            {"tpl": "用五句话讲明白{topic}，举一个具体例子。", "needs": [], "max_words": 600},
            {"tpl": "给新球迷解释{topic}，尽量不用专业术语。", "needs": [], "max_words": 600},
            {"tpl": "{topic}——用三条要点解释，每条一个意思。", "needs": [], "max_words": 500},
        ],
    },
    "pipeline_code": {
        V: [
            {"tpl": "Cho mình lệnh ffmpeg để {topic}, giải thích từng tham số.", "needs": ["re:(ffmpeg|-ss|-vf)"], "min_words": 15},
            {"tpl": "Viết script bash để {topic}, có set -e và in tên file đang xử lý.", "needs": ["re:(ffmpeg|for )"], "min_words": 25},
            {"tpl": "Lệnh ffmpeg để {topic}: xuất H.264 + AAC, crf 20, audio 128k.", "needs": ["ffmpeg", "-crf"], "min_words": 25},
            {"tpl": "Script này lỗi ở đâu, sửa tối thiểu: ffmpeg -i {topic} -c copy out.mp4 (file {topic} không tồn tại).", "needs": ["ffmpeg"], "min_words": 20},
            {"tpl": "Hướng dẫn {topic} bằng ffmpeg, nêu thời gian và dung lượng ước tính.", "needs": ["ffmpeg"], "min_words": 25},
        ],
        E: [
            {"tpl": "Give me the ffmpeg command to {topic}, with each parameter explained.", "needs": ["re:(ffmpeg|-ss|-vf)"], "min_words": 15},
            {"tpl": "Write a bash script to {topic}, with set -e and the filename printed as it runs.", "needs": ["re:(ffmpeg|for )"], "min_words": 25},
            {"tpl": "ffmpeg command to {topic}: H.264 + AAC, crf 20, audio 128k.", "needs": ["ffmpeg", "-crf"], "min_words": 25},
            {"tpl": "What is wrong with this command for {topic} and what is the minimal fix: ffmpeg -i input.mp4 -c copy out.mp4 (input.mp4 missing).", "needs": ["ffmpeg"], "min_words": 20},
        ],
        Z: [
            {"tpl": "用ffmpeg{topic}，把每个参数解释清楚。", "needs": ["ffmpeg"], "max_words": 800},
            {"tpl": "写一个bash脚本{topic}，要有set -e并打印正在处理的文件名。", "needs": ["ffmpeg"], "max_words": 800},
            {"tpl": "用ffmpeg{topic}：输出H.264加AAC，crf 20，音频128k。", "needs": ["ffmpeg"], "max_words": 800},
        ],
    },
    "translate": {
        # id mang ngôn ngữ của CÂU HỎI, lang = ngôn ngữ của CÂU TRẢ LỜI
        V: [
            {"tpl": "Dịch đoạn này sang tiếng Anh, giữ nguyên số liệu: {src}", "needs": ["{num}"], "lang_out": "en", "min_words": 10},
            {"tpl": "Dịch sang tiếng Anh, giữ đúng tỉ số và phút: {src}", "needs": ["{num}"], "lang_out": "en", "min_words": 10},
            {"tpl": "Dịch đoạn này sang tiếng Anh cho tự nhiên, không thêm bình luận: {src}", "needs": ["{num}"], "lang_out": "en", "min_words": 10},
        ],
        E: [
            {"tpl": "Translate to Vietnamese, keep the numbers unchanged: {src}", "needs": ["{num}"], "lang_out": "vi", "min_words": 10},
            {"tpl": "Dịch sang tiếng Việt, giữ nguyên số: {src}", "needs": ["{num}"], "lang_out": "vi", "min_words": 10, "prompt_lang": "vi"},
            {"tpl": "Translate into Vietnamese in a natural football tone, keep the score: {src}", "needs": ["{num}"], "lang_out": "vi", "min_words": 10},
        ],
        Z: [
            {"tpl": "把这段翻成中文，数字保留：{src}", "needs": ["{num}"], "lang_out": "zh", "max_words": 400},
            {"tpl": "把这段翻成英文，保留比分：{src}", "needs": ["{num}"], "lang_out": "en", "min_words": 8},
        ],
    },
}

COUNTS: dict[str, dict[str, int]] = {
    "video_script":  {V: 14, E: 9, Z: 4},
    "title_hook":    {V: 13, E: 8, Z: 4},
    "caption_social": {V: 14, E: 9, Z: 4},
    "football_stats": {V: 13, E: 9, Z: 3},
    "research_brief": {V: 12, E: 8, Z: 3},
    "qa_summary":    {V: 14, E: 9, Z: 4},
    "pipeline_code": {V: 13, E: 8, Z: 3},
    "translate":     {V: 11, E: 7, Z: 4},
}

# qa_summary: marker = thuật ngữ chính của chủ đề. Câu trả lời tốt buộc phải nhắc
# lại nó, nên đây là check công bằng (không phải marker tự bịa ra).
# Thứ tự khớp đúng thứ tự TOPICS["qa_summary"][lang].
QA_KEYS: dict[str, list[str]] = {
    "vi": ["pressing", "xg", "hậu vệ", "việt vị", "tiền vệ trụ", "chuột rút",
           "kèm người", "phạt góc", "var", "thủ môn",
           "tiền vệ trụ", "biểu đồ", "phạt góc", "thủ môn"],
    "en": ["pressing", "xg", "back", "offside", "holding midfielder", "cramp",
           "mark", "corner", "var", "keeper", "midfielder"],
    "zh": ["逼抢", "xg", "三中卫", "越位", "后腰", "抽筋", "盯人", "角球", "var", "门将"],
}

TASK_ORDER = list(COUNTS)


def fill(text: str, i: int, task: str, lang: str) -> str:
    """Điền số liệu cho prompt — cố định theo i để chạy lại ra cùng bộ đề."""
    p = 50 + (i * 7) % 28          # 50..77
    s = 8 + (i * 3) % 14           # 8..21
    on = 2 + (i * 2) % 7
    g = 1 + i % 4
    m1, g1, a1 = 24 + i % 10, 9 + i % 12, 3 + i % 8
    m2, g2, a2 = 22 + i % 9, 7 + i % 11, 4 + i % 9
    x1, x2 = round(1.1 + (i % 9) * 0.2, 2), round(0.6 + (i % 7) * 0.2, 2)
    bad = ["Cực sốc: cầu thủ này khiến cả sân câm lặng!!!", "Bạn sẽ không tin nổi điều xảy ra ở phút 90",
           "TOP 10 bàn thắng đẹp nhất mọi thời đại 2026 mới nhất hot nhất"][i % 3]
    out = text.format(
        topic=TOPICS[task][lang][i % len(TOPICS[task][lang])],
        n=[30, 45, 60, 75, 90][i % 5], p=p, s=s, on=on, g=g,
        m1=m1, g1=g1, a1=a1, m2=m2, g2=g2, a2=a2, x1=x1, x2=x2,
        bad_title=bad,
    )
    return out


def build() -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    tr_counter: dict[str, int] = {}
    for task in TASK_ORDER:
        for lang in (V, E, Z):
            variants = VARIANTS[task][lang]
            count = COUNTS[task][lang]
            for k in range(count):
                v = dict(variants[k % len(variants)])
                # translate: lấy câu nguồn từ pool + ngôn ngữ đích
                if task == "translate":
                    pool = TOPICS[task][lang]
                    src, num = pool[k % len(pool)]
                    prompt_lang = v.get("prompt_lang", lang)
                    prompt = v["tpl"].format(src=src, num=num)
                    out_lang = v.get("lang_out", "en")
                    tr_counter[prompt_lang] = tr_counter.get(prompt_lang, 0) + 1
                    item = {
                        "id": f"{prompt_lang}-translate-{tr_counter[prompt_lang]:02d}",
                        "lang": out_lang,
                        "task": "translate",
                        "prompt": prompt,
                        "needs": [num],
                        "forbid_openings": True,
                    }
                else:
                    prompt = fill(v["tpl"], k, task, lang)
                    needs = list(v.get("needs") or [])
                    if task == "qa_summary":
                        idx = k % len(TOPICS[task][lang])
                        keys = QA_KEYS[lang]
                        needs = [keys[idx % len(keys)]] if keys else []
                    if lang == Z:
                        needs = list(dict.fromkeys(list(needs) + ["re:[\\u4e00-\\u9fff]"]))
                    item = {
                        "id": f"{lang}-{task.replace('_', '-')}-{k + 1:02d}",
                        "lang": lang,
                        "task": task,
                        "prompt": prompt,
                        "needs": needs,
                        "forbid_openings": True,
                    }
                for key in ("min_words", "max_words", "needs_numbers", "max_hashtags"):
                    if v.get(key):
                        item[key] = v[key]
                if lang == Z and "min_words" in item:
                    # tiếng Trung không có khoảng trắng → split() vô nghĩa
                    item.pop("min_words", None)
                if lang == Z and item.get("max_words") and item["max_words"] < 200:
                    item.pop("max_words", None)
                items.append(item)
    return items


# ------------------------------------------------------------------ chấm thử (cùng luật autotrain)

def check_needs(answer: str, needs: list[str]) -> dict[str, bool]:
    hay = unaccent_lower(answer)
    out: dict[str, bool] = {}
    for need in needs:
        token = need.strip()
        if token.startswith("re:"):
            try:
                out[token] = bool(re.search(token[3:], answer or "", re.IGNORECASE | re.MULTILINE))
            except re.error:
                out[token] = False
        else:
            out[token] = unaccent_lower(token) in hay
    return out


def score_item(item: dict[str, Any], answer: str) -> dict[str, Any]:
    checks: dict[str, bool] = {}
    checks.update(check_needs(answer or "", list(item.get("needs") or [])))
    lang = item.get("lang", "vi")
    checks["lang"] = turnlog.detect_lang(answer or "") in ("", lang)
    wc = len((answer or "").split())
    if item.get("min_words"):
        checks["min_words"] = wc >= int(item["min_words"])
    if item.get("max_words"):
        checks["max_words"] = wc <= int(item["max_words"])
    if item.get("needs_numbers"):
        checks["numbers"] = bool(re.search(r"\d", answer or ""))
    if item.get("forbid_openings"):
        head = unaccent_lower((answer or "").strip()[:60])
        checks["no_banned_opening"] = not any(head.startswith(unaccent(o)) for o in BANNED_OPENINGS)
    if item.get("max_hashtags"):
        checks["hashtags"] = len(re.findall(r"#\w+", answer or "")) <= int(item["max_hashtags"])
    checks["non_empty"] = bool((answer or "").strip())
    total = len(checks) or 1
    passed = sum(1 for x in checks.values() if x)
    return {"score": round(100.0 * passed / total, 1), "failed": [k for k, x in checks.items() if not x]}


FILL = {
    "vi": "Phần này viết bằng tiếng Việt có dấu, nêu số liệu cụ thể và hướng dẫn rõ ràng cho người xem.",
    "en": "This section is written in English with concrete numbers and clear direction for the viewer.",
    "zh": "本节用简体中文书写，包含具体数字与清晰的观看指引。",
}
NUMBERS = {
    "vi": "- 90 phút · 2 bàn · 62% kiểm soát bóng",
    "en": "- 90 minutes · 2 goals · 62% possession",
    "zh": "- 90分钟 · 2个进球 · 62%控球率",
}


SCAFFOLD = {
    "vi": {
        "opt": "Phương án", "facts": "Số liệu: 62% và 3 dữ kiện.",
        "bullet": "- Ý chính: 62% kiểm soát bóng và 15 lần sút.",
        "example": "Ví dụ cụ thể: phút 63, tiền vệ trụ chặn bóng rồi mở pha phản công.",
        "q": "Bạn nghĩ pha bóng đó có xứng đáng penalty không?",
        "tags": "#bongda #highlight #crazytop",
    },
    "en": {
        "opt": "Option", "facts": "Numbers: 62% and 3 facts.",
        "bullet": "- Key point: 62% possession and 15 shots.",
        "example": "A concrete example: minute 63, the holding midfielder wins it and starts the counter.",
        "q": "Do you think that challenge was a penalty?",
        "tags": "#football #highlights #crazytop",
    },
    "zh": {
        "opt": "方案", "facts": "数据：控球率62%，射门15次。",
        "bullet": "- 要点：控球率62%，射门15次。",
        "example": "举个例子：第63分钟后腰断球，随后发动反击。",
        "q": "你觉得那次犯规该判点球吗？",
        "tags": "#足球 #集锦 #数据",
    },
}


def stub(item: dict[str, Any], quality: str = "good") -> str:
    """Câu trả lời mẫu ĐÚNG khuôn, để chứng minh đề này đạt được 100/100."""
    if quality == "bad":
        return "ok"
    lang = item.get("lang", "vi")
    fill_text = FILL.get(lang, FILL["vi"])
    sc = SCAFFOLD.get(lang, SCAFFOLD["vi"])
    parts: list[str] = []
    for need in list(item.get("needs") or []):
        if need.startswith("re:"):
            pat = need[3:]
            if pat.startswith("^[-"):
                parts.append(sc["bullet"])
            elif "ffmpeg" in pat or "-ss" in pat or "-vf" in pat:
                parts.append("ffmpeg -ss 00:00:20 -to 00:00:50 -i in.mp4 -c copy out.mp4")
            elif "for " in pat:
                parts.append('for f in *.mp4; do ffmpeg -i "$f" -c copy "out_$f"; done')
            elif "\\d" in pat:
                parts.append(sc["facts"])
            elif "u4e00" in pat:
                parts.append(fill_text)
            else:
                parts.append(sc["example"])
        else:
            token = need.strip()
            if re.fullmatch(r"\d\)", token):
                parts.append(f"{token} {sc['opt']} — {fill_text}")
            elif token.startswith("#"):
                parts.append(sc["tags"])
            elif token == "?":
                parts.append(sc["q"])
            else:
                parts.append(f"**{token}:** {fill_text}")
    base = "\n".join(parts) if parts else fill_text
    if item.get("needs_numbers"):
        base += "\n" + NUMBERS.get(lang, NUMBERS["vi"])
    if item.get("max_hashtags"):
        base += "\n" + sc["tags"]
    min_w = int(item.get("min_words") or 0)
    guard = 0
    while len(base.split()) < min_w and guard < 80:
        base += "\n" + fill_text
        guard += 1
    max_w = int(item.get("max_words") or 0)
    if max_w and len(base.split()) > max_w:
        base = " ".join(base.split()[:max_w])
    return base


def validate(items: list[dict[str, Any]]) -> dict[str, Any]:
    problems: list[str] = []
    ids = Counter(x["id"] for x in items)
    for k, n in ids.items():
        if n > 1:
            problems.append(f"id trùng: {k} ×{n}")

    hashes: list[tuple[str, str]] = []
    for it in items:
        for key in ("id", "lang", "task", "prompt"):
            if not it.get(key):
                problems.append(f"thiếu {key}: {it.get('id')}")
        if it["lang"] not in ("vi", "en", "zh"):
            problems.append(f"lang lạ: {it['id']} = {it['lang']}")
        for need in it.get("needs") or []:
            if not str(need).strip():
                problems.append(f"need rỗng: {it['id']}")
            elif str(need).startswith("re:"):
                try:
                    re.compile(str(need)[3:])
                except re.error as exc:
                    problems.append(f"regex hỏng: {it['id']} {need} ({exc})")
        if it.get("min_words") and it.get("max_words") and it["min_words"] > it["max_words"]:
            problems.append(f"min_words > max_words: {it['id']}")

        good = score_item(it, stub(it))
        if good["score"] < 100:
            problems.append(f"đề không thể đạt 100: {it['id']} thiếu {good['failed']}")
        bad = score_item(it, stub(it, "bad"))
        if bad["score"] >= 100:
            problems.append(f"đề không phân biệt được: {it['id']} (câu rác vẫn 100)")

        h = turnlog.simhash64(it["prompt"])
        for h2, id2 in hashes:
            if turnlog.hamming(h, h2) < 4:
                problems.append(f"prompt gần trùng: {it['id']} ~ {id2}")
        hashes.append((h, it["id"]))

    dist = {
        "total": len(items),
        "by_lang": dict(Counter(x["lang"] for x in items)),
        "by_task": dict(Counter(x["task"] for x in items)),
        "by_cell": {f"{t}/{lg}": n for t in TASK_ORDER for lg in (V, E, Z) for n in [sum(1 for x in items if x["task"] == t and x["lang"] == lg)] if n},
    }
    return {"ok": not problems, "problems": problems, "dist": dist}


# ------------------------------------------------------------------ CLI

def main() -> int:
    ap = argparse.ArgumentParser(description="Sinh/kiểm bộ đề golden_set.jsonl")
    ap.add_argument("--check", action="store_true", help="chỉ kiểm file đang có")
    ap.add_argument("--count", action="store_true", help="chỉ xem phân bố")
    ap.add_argument("--out", default=str(GOLDEN))
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    if args.check or args.count:
        if not GOLDEN.exists():
            print(f"Không thấy {GOLDEN}")
            return 2
        items = [json.loads(line) for line in GOLDEN.read_text(encoding="utf-8").splitlines() if line.strip()]
        res = validate(items)
        print(json.dumps(res["dist"], ensure_ascii=False, indent=2))
        for p in res["problems"][:40]:
            print("  ! " + p)
        print(f"{'OK' if res['ok'] else 'CÓ LỖI'} · {len(res['problems'])} vấn đề")
        return 0 if res["ok"] else 3

    items = build()
    res = validate(items)
    if not res["ok"]:
        print("KHÔNG GHI — bộ đề có lỗi:")
        for p in res["problems"][:40]:
            print("  ! " + p)
        return 3

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    if out.exists() and not BACKUP_V1.exists():
        BACKUP_V1.write_bytes(out.read_bytes())
        print(f"Đã sao lưu bộ cũ → {BACKUP_V1}")

    out.write_text("".join(json.dumps(x, ensure_ascii=False) + "\n" for x in items), encoding="utf-8")
    if args.json:
        print(json.dumps(res["dist"], ensure_ascii=False))
    else:
        print(f"GOLDEN ok · {len(items)} đề → {out}")
        print(f"  ngôn ngữ: {res['dist']['by_lang']}")
        print(f"  việc: {res['dist']['by_task']}")
        print("  tự chấm: 100/100 với câu trả lời mẫu, <100 với câu rác — mọi đề đều phân biệt được")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
