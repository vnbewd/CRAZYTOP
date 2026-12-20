# -*- coding: utf-8 -*-
"""tools/migrate_log_v1.py — bê log cũ (data/telemetry.jsonl) sang TURN LOG v2.

Vì sao cần: log v1 đã ghi rồi thì không bỏ được (mỗi dòng là 1 cặp hỏi–đáp thật),
nhưng thiếu turn_id/session/signals/split. Script này đọc lại, che PII lần nữa
(che 2 lần vẫn an toàn), chấm lại điểm thô, đoán task, rồi ghi sang
`data/turnlog.sqlite3`.

Chạy thử trước, xem 5 dòng đầu:
    python3 tools/migrate_log_v1.py --dry-run

Ghi thật:
    python3 tools/migrate_log_v1.py --src data/telemetry.jsonl

Script KHÔNG sửa file v1. Chạy lại nhiều lần không nhân đôi (bỏ qua simhash đã có).
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core import turnlog  # noqa: E402


def read_jsonl(path: Path, limit: int = 0):
    if not path.exists():
        return
    with path.open("r", encoding="utf-8") as f:
        for i, line in enumerate(f):
            if limit and i >= limit:
                return
            line = line.strip()
            if not line:
                continue
            try:
                yield json.loads(line)
            except json.JSONDecodeError:
                continue


def split_messages(obj: dict) -> tuple[str, str, str]:
    """Tách (system, user, assistant) từ record v1."""
    system = user = assistant = ""
    for m in obj.get("messages") or []:
        role = (m.get("role") or "").lower()
        content = m.get("content") or ""
        if role == "system":
            system = content
        elif role == "user":
            user = content
        elif role == "assistant":
            assistant = content
    return system, user, assistant


def main() -> int:
    ap = argparse.ArgumentParser(description="Migrate telemetry v1 → turnlog v2")
    ap.add_argument("--src", default=str(ROOT / "data" / "telemetry.jsonl"))
    ap.add_argument("--db", default="")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    src = Path(args.src)
    if not src.exists():
        print(f"Không thấy {src} — chưa có gì để migrate (đúng nếu bot chưa ghi log v1).")
        return 0

    db = Path(args.db) if args.db else None
    existing: set[str] = set()
    try:
        with turnlog._db(db) as con:  # noqa: SLF001 — cùng package
            # so trùng theo simhash của CÂU HỎI (giống bước chọn existing bên dưới)
            for (pt,) in con.execute("SELECT prompt_text FROM turns"):
                if pt:
                    existing.add(turnlog.simhash64(pt))
    except Exception as exc:  # noqa: BLE001
        print(f"Không mở được DB: {exc}")
        return 2

    seen: set[str] = set()
    stat = {"read": 0, "ok": 0, "skip_dup": 0, "skip_bad": 0, "error": 0}
    samples: list[dict] = []

    for obj in read_jsonl(src, args.limit):
        stat["read"] += 1
        system, user, assistant = split_messages(obj)
        if not user.strip() or not assistant.strip():
            stat["skip_bad"] += 1
            continue
        h = turnlog.simhash64(turnlog.redact(user)[0])
        if h in existing or h in seen:
            stat["skip_dup"] += 1
            continue
        seen.add(h)

        rows = {
            "user_text": user,
            "answer": assistant,
            "lang": obj.get("lang") or "",
            "provider": obj.get("provider") or "local",
            "model": obj.get("model") or "",
            "ttft_ms": obj.get("ttft_ms"),
            "total_ms": obj.get("total_ms"),
            "skills": obj.get("skills") or [],
            "tool_trace": obj.get("tools") or [],
            "system_prompt": system,
            "ts": float(obj.get("ts") or 0) or None,
            "route": f"v1:{obj.get('provider') or 'local'}",
            "meta": {
                "from": "telemetry-v1",
                "v1_quality": obj.get("quality"),
                "v1_trainable": obj.get("trainable"),
                "v1_corpus_policy": obj.get("corpus_policy"),
            },
        }
        if args.dry_run:
            if len(samples) < 5:
                samples.append({
                    "ts": obj.get("ts"),
                    "lang": rows["lang"],
                    "task": turnlog.infer_task(user),
                    "user": turnlog.redact(user)[0][:80],
                    "answer_chars": len(assistant),
                })
            stat["ok"] += 1
            continue

        res = turnlog.log_turn(db_path=db, jsonl=False, **rows)
        if res.get("ok"):
            # dữ liệu lịch sử: đóng luôn, không có lượt sau để gắn tín hiệu
            turnlog.close_turn(res["turn_id"], db_path=db)
            stat["ok"] += 1
        else:
            stat["error"] += 1

    if args.dry_run:
        print("DRY-RUN — 5 dòng đầu:")
        for s in samples:
            print(json.dumps(s, ensure_ascii=False))
    out = {"ok": True, "dry_run": args.dry_run, "src": str(src), "stats": stat}
    if not args.dry_run:
        out["db_stats"] = turnlog.stats(db)
    if args.json:
        print(json.dumps(out, ensure_ascii=False, indent=2))
    else:
        print(
            f"MIGRATE {'(dry-run) ' if args.dry_run else ''}"
            f"đọc {stat['read']} · ghi {stat['ok']} · trùng {stat['skip_dup']} · "
            f"hỏng {stat['skip_bad']} · lỗi {stat['error']}"
        )
        if not args.dry_run:
            st = out["db_stats"]
            print(f"  DB: {st.get('total')} lượt · ngôn ngữ {st.get('by_lang')} · việc {st.get('by_task')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
