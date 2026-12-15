"""Ring 1 — skills registry: quét thư mục skills/, chọn skill khớp yêu cầu.

Định dạng 1 skill = 1 file .md, có front-matter:

    ---
    name: video_script
    title: Kịch bản video
    triggers: kịch bản, script, hook, video, beat, cta
    tools: video_info, fetch_url
    priority: 10
    ---
    (nội dung hướng dẫn)

Thêm năng lực = thả file mới vào skills/. KHÔNG sửa code, KHÔNG train lại.
Đây là điểm khác biệt cốt lõi so với "train từ số 0": năng lực mọc thêm vô hạn.
"""
from __future__ import annotations

import os
import re
import unicodedata
from pathlib import Path

SKILLS_DIR = Path(os.getenv("SKILLS_DIR", Path(__file__).resolve().parent.parent / "skills"))
MAX_SKILLS_PER_TURN = int(os.getenv("MAX_SKILLS_PER_TURN", "2"))
_INDEX: dict[str, tuple[float, dict]] = {}


def _strip_accents(s: str) -> str:
    s = unicodedata.normalize("NFD", s)
    return "".join(ch for ch in s if unicodedata.category(ch) != "Mn").replace("đ", "d").replace("Đ", "D")


def _parse(path: Path) -> dict:
    raw = path.read_text(encoding="utf-8")
    meta: dict[str, str] = {}
    body = raw
    m = re.match(r"^---\s*\n(.*?)\n---\s*\n?(.*)$", raw, re.S)
    if m:
        for line in m.group(1).splitlines():
            if ":" not in line:
                continue
            k, v = line.split(":", 1)
            meta[k.strip().lower()] = v.strip()
        body = m.group(2)
    triggers = [x.strip().lower() for x in (meta.get("triggers") or "").split(",") if x.strip()]
    return {
        "name": meta.get("name") or path.stem,
        "title": meta.get("title", ""),
        "triggers": triggers,
        "triggers_norm": [_strip_accents(t) for t in triggers],
        "tools": [x.strip() for x in (meta.get("tools") or "").split(",") if x.strip()],
        "priority": int(meta.get("priority") or 0),
        "body": body.strip(),
        "path": str(path),
        "version": meta.get("version", "1"),
    }


def load_all(force: bool = False) -> list[dict]:
    """Quét lại thư mục, cache theo mtime. Bot đang chạy vẫn nhận skill mới."""
    if not SKILLS_DIR.exists():
        return []
    out: list[dict] = []
    for p in sorted(SKILLS_DIR.glob("*.md")):
        if p.name.lower().startswith(("readme", "_template")):
            continue
        try:
            mtime = p.stat().st_mtime
            hit = _INDEX.get(str(p))
            if force or not hit or hit[0] != mtime:
                _INDEX[str(p)] = (mtime, _parse(p))
            out.append(_INDEX[str(p)][1])
        except Exception:  # file hỏng thì bỏ qua, không làm sập bot
            continue
    return out


def score(skill: dict, message: str) -> int:
    """Chấm điểm khớp. Không gọi model — rẻ, chạy mỗi lượt được."""
    msg = _strip_accents((message or "").lower())
    if not msg:
        return 0
    s = 0
    for t in skill.get("triggers", []):
        if not t:
            continue
        tn = _strip_accents(t)
        if tn in msg:
            s += 10 if len(tn) > 3 else 6
    # tên skill xuất hiện nguyên văn
    if _strip_accents(skill["name"].replace("_", " ")) in msg:
        s += 20
    # câu dài thường là việc thật, ưu tiên skill có priority cao
    if s:
        s += int(skill.get("priority") or 0)
    return s


def pick(message: str, limit: int = MAX_SKILLS_PER_TURN) -> list[dict]:
    scored = [(score(sk, message), sk) for sk in load_all()]
    scored = [x for x in scored if x[0] > 0]
    scored.sort(key=lambda x: x[0], reverse=True)
    return [sk for _, sk in scored[:limit]]


def names(skills: list[dict]) -> list[str]:
    return [s.get("name", "") for s in skills]


if __name__ == "__main__":  # chạy tay để kiểm tra: python3 -m core.skills "viết kịch bản"
    import sys

    q = " ".join(sys.argv[1:]) or "viết kịch bản video bóng đá"
    for item in load_all():
        print(f"{item['name']:<20} priority={item['priority']:<3} score={score(item, q)}")
    print("→ chọn:", names(pick(q)))
