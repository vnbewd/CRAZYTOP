# -*- coding: utf-8 -*-
"""tools/export_clean.py — xuất log thật → dataset sạch cho autotrain, + đề golden.

Ba việc, tách rời, chạy được riêng:

  export  Đọc `data/turnlog.sqlite3` → `training/dataset/raw_pairs.raw.jsonl`
          (đúng format `{"user","assistant","lang","task","src"}` mà
          `training/autotrain.py build` đang đọc). Đánh dấu `export_batch`
          để lần sau không xuất lại.

  clean   Lọc theo đúng luật của pipeline (`Gate`: quá ngắn / quá dài / nhắc lại
          yêu cầu / placeholder / mở bài bị cấm / lặp từ / sai ngôn ngữ), cộng
          thêm 2 tín hiệu chỉ v2 mới có (người dùng sửa lại, hỏi lại), khử trùng
          gần bằng simhash, cân ngôn ngữ, rồi ghi:
            - training/dataset/raw_pairs.jsonl   ← autotrain build đọc file này
            - training/sft_clean.jsonl           ← {"messages":[...]} dùng trực tiếp
            - training/dataset/report.clean.json ← số liệu, lý do loại
          Không ghi đè `report.json` của autotrain.

  golden  Gom câu hỏi thật lặp lại (cùng việc, gần trùng câu chữ) mà bộ đề
          hiện tại chưa phủ → `training/golden_candidates.jsonl` để bạn duyệt
          tay rồi thêm vào golden_set. Không tự thêm.

Chạy:
    python3 tools/export_clean.py stats
    python3 tools/export_clean.py export --since 2026-12-01
    python3 tools/export_clean.py clean
    python3 tools/export_clean.py run            # export + clean + golden
    python3 tools/export_clean.py prune --days 90

Nguyên tắc: script chỉ ĐỌC log và GHI file dataset. Không gọi API, không sửa
`data/bot.sqlite3`, không train gì.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core import turnlog  # noqa: E402

MIN_USER = 8
MIN_REPLY = 60
MAX_REPLY = 9000
MAX_REPEAT = 0.30
BANNED_OPENINGS = (
    "chắc chắn rồi", "câu hỏi hay", "tất nhiên rồi", "dưới đây là", "đây là kết quả",
    "certainly", "of course", "great question", "here is the", "here's the", "sure,",
)
PLACEHOLDER = re.compile(
    r"(<DÁN NGUYÊN VĂN|TODO|FIXME|lorem ipsum|\[CẦN ĐIỀN\]|\[điền\])", re.IGNORECASE
)
DUP_HAMMING = 3


# ------------------------------------------------------------------ đường dẫn

def paths(root: Path) -> dict[str, Path]:
    tr = root / "training"
    ds = tr / "dataset"
    return {
        "training": tr,
        "dataset": ds,
        "raw_all": ds / "raw_pairs.raw.jsonl",
        "raw_clean": ds / "raw_pairs.jsonl",
        "sft_clean": tr / "sft_clean.jsonl",
        "report": ds / "report.clean.json",
        "candidates": tr / "golden_candidates.jsonl",
        "golden": tr / "golden_set.jsonl",
        "db": root / "data" / "turnlog.sqlite3",
    }


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime())


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    out: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return out


def write_jsonl(path: Path, rows: Iterable[dict[str, Any]]) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    n = 0
    with path.open("w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
            n += 1
    return n


def _norm(text: str) -> str:
    t = (text or "").lower()
    t = re.sub(r"[^0-9a-zà-ỹđ\s]", " ", t)
    return re.sub(r"\s+", " ", t).strip()


# ------------------------------------------------------------------ luật lọc

@dataclass
class GateCfg:
    min_user: int = MIN_USER
    min_reply: int = MIN_REPLY
    max_reply: int = MAX_REPLY
    max_repeat: float = MAX_REPEAT
    min_quality: float = 0.55
    keep_corrected: bool = False


def gate(row: dict[str, Any], cfg: GateCfg) -> list[str]:
    """Trả danh sách lý do loại. Rỗng = giữ."""
    reasons: list[str] = []
    user = re.sub(r"\s+", " ", str(row.get("user") or "")).strip()
    reply = re.sub(r"\s+", " ", str(row.get("assistant") or "")).strip()
    lang = str(row.get("lang") or "") or turnlog.detect_lang(user)

    if not user or not reply:
        return ["empty"]
    if len(user) < cfg.min_user:
        reasons.append("user_too_short")
    if len(reply) < cfg.min_reply:
        reasons.append("reply_too_short")
    if len(reply) > cfg.max_reply:
        reasons.append("reply_too_long")
    if len(user) > 20 and _norm(user) and _norm(user) in _norm(reply):
        reasons.append("echo_prompt")
    if PLACEHOLDER.search(reply):
        reasons.append("placeholder")

    head = turnlog._normal(reply[:60])  # noqa: SLF001 — cùng package
    if any(head.startswith(turnlog._normal(o)) for o in BANNED_OPENINGS):  # noqa: SLF001
        reasons.append("banned_opening")

    if turnlog.repetition_ratio(reply) > cfg.max_repeat:
        reasons.append("repetitive")

    got = turnlog.detect_lang(reply)
    if lang in ("vi", "en", "zh") and got and got != lang:
        reasons.append("lang_mismatch")

    q = row.get("quality")
    if q is not None and float(q) < cfg.min_quality:
        reasons.append("low_quality")

    sig = row.get("signals") or {}
    if not cfg.keep_corrected:
        if sig.get("corrected"):
            reasons.append("user_corrected")
        if sig.get("reask"):
            reasons.append("user_reask")

    if str(row.get("status") or "closed") == "dropped":
        reasons.append(row.get("drop_reason") or "dropped")

    return reasons


# ------------------------------------------------------------------ export

def cmd_export(args: argparse.Namespace) -> int:
    p = paths(Path(args.root))
    since = None
    if args.since:
        since = time.mktime(time.strptime(args.since, "%Y-%m-%d"))
    rows: list[dict[str, Any]] = []
    for t in turnlog.iter_turns(
        since=since, status=("closed",), min_quality=args.min_quality,
        batch=None if args.re_export else "", db_path=p["db"],
    ):
        if args.limit and len(rows) >= args.limit:
            break
        rows.append({
            "user": t.get("prompt_text") or "",
            "assistant": t.get("answer_text") or "",
            "lang": t.get("lang") or "",
            "task": t.get("task") or "",
            "src": f"turnlog:{(t.get('route') or 'na').split(':')[0]}",
            "turn_id": t.get("turn_id"),
            "quality": t.get("quality"),
            "signals": t.get("signals") or {},
            "status": t.get("status"),
            "ts": t.get("ts"),
        })

    batch = args.batch or time.strftime("%Y-%m-%dT%H-%M", time.localtime())
    if args.dry_run:
        print(f"DRY-RUN export: {len(rows)} lượt → {p['raw_all']} (batch {batch})")
        for r in rows[:5]:
            print(json.dumps({k: r[k] for k in ("lang", "task", "src", "user")}, ensure_ascii=False)[:200])
        return 0

    n = write_jsonl(p["raw_all"], rows)
    if rows and not args.no_mark:
        with turnlog._db(p["db"]) as con:  # noqa: SLF001
            con.executemany(
                "UPDATE turns SET export_batch=?, exported_at=? WHERE turn_id=?",
                [(batch, _now(), r["turn_id"]) for r in rows if r.get("turn_id")],
            )
            con.commit()
    print(f"EXPORT ok · {n} lượt → {p['raw_all']} · batch {batch}")
    return 0


# ------------------------------------------------------------------ clean

def cmd_clean(args: argparse.Namespace) -> int:
    p = paths(Path(args.root))
    cfg = GateCfg(
        min_user=args.min_user, min_reply=args.min_reply, max_reply=args.max_reply,
        min_quality=args.min_quality, keep_corrected=args.keep_corrected,
    )

    inputs: list[Path] = [p["raw_all"]]
    inputs += [Path(x) for x in (args.input or [])]
    if args.with_v1:
        inputs.append(Path(args.with_v1))
    rows: list[dict[str, Any]] = []
    for path in inputs:
        if path.exists():
            rows.extend(read_jsonl(path))

    # Chỉ đọc DB khi không có file nào (tránh đếm trùng 2 lần cùng một lượt)
    if not rows and not args.no_db:
        for t in turnlog.iter_turns(status=("closed",), db_path=p["db"], limit=args.db_limit):
            rows.append({
                "user": t.get("prompt_text") or "", "assistant": t.get("answer_text") or "",
                "lang": t.get("lang") or "", "task": t.get("task") or "",
                "src": f"turnlog:{(t.get('route') or 'na').split(':')[0]}",
                "quality": t.get("quality"), "signals": t.get("signals") or {},
            })

    if not rows:
        print("CLEAN dừng: không có mẫu nào. Chạy `export` trước, hoặc kiểm tra DB.")
        return 2

    stats: Counter = Counter()
    drop: Counter = Counter()
    kept: list[dict[str, Any]] = []
    seenp: list[str] = []  # simhash câu hỏi đã giữ

    for row in rows:
        stats[f"src:{row.get('src', '?')}"] += 1
        reasons = gate(row, cfg)
        if reasons:
            for r in reasons:
                drop[r] += 1
            continue
        h = turnlog.simhash64(row.get("user") or "")
        if any(turnlog.hamming(h, s) <= DUP_HAMMING for s in seenp[-4000:]):
            drop["near_dup_prompt"] += 1
            continue
        seenp.append(h)
        lang = row.get("lang") or turnlog.detect_lang(row.get("user") or "") or "vi"
        kept.append({
            "user": row["user"], "assistant": row["assistant"], "lang": lang,
            "task": row.get("task") or turnlog.infer_task(row.get("user") or ""),
            "src": row.get("src") or "?",
            "quality": float(row.get("quality") or 0.0),
            "ts": row.get("ts") or 0,
        })
        stats["kept"] += 1

    balance_info: dict[str, Any] = {}
    if not args.no_balance and kept:
        kept, balance_info = _balance(kept, max_share=args.max_share)

    # tách val theo simhash để val không trùng train (nếu người dùng muốn tự chia)
    warnings: list[str] = []
    by_lang = Counter(r["lang"] for r in kept)
    if len(kept) < 300:
        warnings.append(f"chỉ {len(kept)} mẫu (<300) — chưa nên train, cứ để log chạy tiếp")
    if kept and by_lang.most_common(1)[0][1] / len(kept) > 0.8:
        warnings.append(f"một ngôn ngữ chiếm >80% ({by_lang.most_common(1)[0]}) — cân lại hoặc thêm mẫu ngôn ngữ kia")
    if "zh" not in by_lang:
        warnings.append("không có mẫu tiếng Trung — nếu bot có người dùng zh thì tập sẽ lệch")

    out_rows = [{k: r[k] for k in ("user", "assistant", "lang", "task", "src")} for r in kept]
    n = write_jsonl(p["raw_clean"], out_rows)
    sft = [{"messages": [{"role": "user", "content": r["user"]},
                         {"role": "assistant", "content": r["assistant"]}]} for r in kept]
    write_jsonl(p["sft_clean"], sft)

    report = {
        "at": _now(),
        "schema": "export-clean/1",
        "root": str(p["training"].parent),
        "inputs": [str(x) for x in inputs],
        "raw": len(rows),
        "kept": len(kept),
        "dropped": dict(drop.most_common()),
        "by_lang": dict(by_lang),
        "by_task": dict(Counter(r["task"] for r in kept).most_common()),
        "by_src": dict(Counter(r["src"] for r in kept).most_common()),
        "balance": balance_info,
        "config": {
            "min_user": cfg.min_user, "min_reply": cfg.min_reply, "max_reply": cfg.max_reply,
            "max_repeat": cfg.max_repeat, "min_quality": cfg.min_quality,
            "dup_hamming": DUP_HAMMING,
        },
        "outputs": {"raw_pairs": str(p["raw_clean"]), "sft_clean": str(p["sft_clean"])},
        "warnings": warnings,
    }
    p["report"].parent.mkdir(parents=True, exist_ok=True)
    p["report"].write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"CLEAN ok · đọc {len(rows)} · giữ {n} · loại {sum(drop.values())}")
    for k, v in drop.most_common(8):
        print(f"  - {k:20s} {v}")
    print(f"  ngôn ngữ: {dict(by_lang)}")
    print(f"  → {p['raw_clean']} (autotrain build đọc file này)")
    print(f"  → {p['sft_clean']}")
    print(f"  → {p['report']}")
    for w in warnings:
        print(f"  ! {w}")
    return 0


def _balance(rows: list[dict[str, Any]], max_share: float = 0.8) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Cắt bớt ngôn ngữ chiếm quá max_share. Không bịa thêm mẫu."""
    if not rows:
        return rows, {}
    by_lang: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        by_lang.setdefault(r["lang"], []).append(r)
    total = len(rows)
    info: dict[str, Any] = {"before": {k: len(v) for k, v in by_lang.items()}}
    changed = False
    for lang, items in by_lang.items():
        others = total - len(items)
        if others <= 0:
            continue
        max_keep = int(others * max_share / (1 - max_share))
        if len(items) > max_keep > 0:
            items.sort(key=lambda r: (-float(r.get("quality") or 0), -float(r.get("ts") or 0)))
            by_lang[lang] = items[:max_keep]
            changed = True
    out = [r for items in by_lang.values() for r in items]
    out.sort(key=lambda r: (r.get("lang") or "", r.get("task") or "", float(r.get("ts") or 0)))
    info["after"] = {k: len(v) for k, v in by_lang.items()}
    info["changed"] = changed
    info["max_share"] = max_share
    return out, info


# ------------------------------------------------------------------ golden candidates

def cmd_golden(args: argparse.Namespace) -> int:
    p = paths(Path(args.root))
    rows = read_jsonl(p["raw_clean"]) or read_jsonl(p["raw_all"])
    if not rows:
        print("GOLDEN dừng: chưa có raw_pairs. Chạy `clean` trước.")
        return 2
    existing = read_jsonl(p["golden"])

    clusters: list[dict[str, Any]] = []
    for row in rows:
        prompt = row.get("user") or ""
        if len(prompt) < 12:
            continue
        h = turnlog.simhash64(prompt)
        lang = row.get("lang") or turnlog.detect_lang(prompt) or "vi"
        task = row.get("task") or turnlog.infer_task(prompt)
        for c in clusters:
            if c["task"] == task and c["lang"] == lang and turnlog.hamming(h, c["hash"]) <= args.cluster_hamming:
                c["prompts"].append(prompt)
                break
        else:
            clusters.append({"task": task, "lang": lang, "hash": h, "prompts": [prompt]})

    # câu đã có trong bộ đề thì bỏ qua
    ex_hashes = [(turnlog.simhash64(x.get("prompt") or ""), x.get("task"), x.get("lang")) for x in existing]

    out: list[dict[str, Any]] = []
    for c in clusters:
        reps = sorted(c["prompts"], key=len)
        rep = reps[len(reps) // 2]
        freq = len(c["prompts"])
        if freq < args.min_freq:
            continue
        h = turnlog.simhash64(rep)
        if any(t == c["task"] and turnlog.hamming(h, eh) <= 8 for eh, t, _ in ex_hashes):
            continue
        out.append({
            "id": f"cand-{c['lang']}-{c['task']}-{len(out) + 1:03d}",
            "lang": c["lang"],
            "task": c["task"],
            "prompt": rep,
            "needs": [],
            "note": f"từ log thật · xuất hiện {freq} lần · cần điền needs/min_words trước khi thêm",
            "examples": reps[:3],
        })
        if args.limit and len(out) >= args.limit:
            break

    n = write_jsonl(p["candidates"], out)
    print(f"GOLDEN ok · {n} đề ứng viên → {p['candidates']}")
    for item in out[:8]:
        print(f"  [{item['lang']}/{item['task']}] {item['prompt'][:80]}")
    return 0


# ------------------------------------------------------------------ stats / prune

def cmd_stats(args: argparse.Namespace) -> int:
    p = paths(Path(args.root))
    st = turnlog.stats(p["db"])
    print(json.dumps(st, ensure_ascii=False, indent=2))
    for name in ("raw_all", "raw_clean", "sft_clean"):
        f = p[name]
        if f.exists():
            print(f"{name}: {len(read_jsonl(f))} dòng · {f}")
    return 0 if st.get("ok") else 2


def cmd_prune(args: argparse.Namespace) -> int:
    p = paths(Path(args.root))
    res = turnlog.prune(days=args.days, keep_labeled=not args.drop_labeled)
    print(json.dumps(res, ensure_ascii=False))
    return 0 if res.get("ok") else 2


def cmd_run(args: argparse.Namespace) -> int:
    rc = cmd_export(args)
    if rc:
        return rc
    args.no_db = True  # vừa export ra file rồi, clean đọc file để khỏi đếm trùng
    rc = cmd_clean(args)
    if rc:
        return rc
    return cmd_golden(args)


# ------------------------------------------------------------------ CLI

def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="Xuất + làm sạch log CRAZYTOP thành dataset")
    ap.add_argument("--root", default=str(ROOT), help="thư mục project (mặc định: gốc repo)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sp = sub.add_parser("stats", help="xem log đang có gì")
    sp.set_defaults(func=cmd_stats)

    sp = sub.add_parser("export", help="log DB → raw_pairs.raw.jsonl")
    sp.add_argument("--since", default="", help="YYYY-MM-DD")
    sp.add_argument("--batch", default="")
    sp.add_argument("--min-quality", type=float, default=0.0)
    sp.add_argument("--limit", type=int, default=0)
    sp.add_argument("--re-export", action="store_true", help="lấy cả lượt đã xuất trước đó")
    sp.add_argument("--no-mark", action="store_true", help="không đánh dấu batch trong DB")
    sp.add_argument("--dry-run", action="store_true")
    sp.set_defaults(func=cmd_export)

    sp = sub.add_parser("clean", help="lọc + khử trùng + cân ngôn ngữ → raw_pairs.jsonl")
    sp.add_argument("--input", action="append", help="thêm file jsonl nguồn")
    sp.add_argument("--with-v1", default="", help="gộp log v1, vd data/telemetry.jsonl")
    sp.add_argument("--db-limit", type=int, default=0)
    sp.add_argument("--no-db", action="store_true", help="chỉ đọc file, không đọc DB")
    sp.add_argument("--min-user", type=int, default=MIN_USER)
    sp.add_argument("--min-reply", type=int, default=MIN_REPLY)
    sp.add_argument("--max-reply", type=int, default=MAX_REPLY)
    sp.add_argument("--min-quality", type=float, default=0.55)
    sp.add_argument("--keep-corrected", action="store_true", help="giữ cả mẫu bị người dùng sửa")
    sp.add_argument("--no-balance", action="store_true")
    sp.add_argument("--max-share", type=float, default=0.8)
    sp.set_defaults(func=cmd_clean)

    sp = sub.add_parser("golden", help="đề xuất đề eval từ câu hỏi thật")
    sp.add_argument("--min-freq", type=int, default=2)
    sp.add_argument("--cluster-hamming", type=int, default=6)
    sp.add_argument("--limit", type=int, default=0)
    sp.set_defaults(func=cmd_golden)

    sp = sub.add_parser("prune", help="xoá lượt cũ khỏi DB")
    sp.add_argument("--days", type=int, default=90)
    sp.add_argument("--drop-labeled", action="store_true", help="xoá cả lượt đã gắn nhãn")
    sp.set_defaults(func=cmd_prune)

    sp = sub.add_parser("run", help="export + clean + golden")
    sp.add_argument("--since", default="")
    sp.add_argument("--batch", default="")
    sp.add_argument("--limit", type=int, default=0)
    sp.add_argument("--re-export", action="store_true")
    sp.add_argument("--no-mark", action="store_true")
    sp.add_argument("--dry-run", action="store_true")
    sp.add_argument("--min-quality", type=float, default=0.55)
    sp.add_argument("--keep-corrected", action="store_true")
    sp.add_argument("--no-balance", action="store_true")
    sp.add_argument("--max-share", type=float, default=0.8)
    sp.add_argument("--input", action="append")
    sp.add_argument("--with-v1", default="")
    sp.add_argument("--db-limit", type=int, default=0)
    sp.add_argument("--min-user", type=int, default=MIN_USER)
    sp.add_argument("--min-reply", type=int, default=MIN_REPLY)
    sp.add_argument("--max-reply", type=int, default=MAX_REPLY)
    sp.add_argument("--min-freq", type=int, default=2)
    sp.add_argument("--cluster-hamming", type=int, default=6)
    sp.add_argument("--no-db", action="store_true")
    sp.set_defaults(func=cmd_run)
    return ap


def main(argv: list[str] | None = None) -> int:
    ap = build_parser()
    args = ap.parse_args(argv)
    if not hasattr(args, "no_db"):
        args.no_db = False
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
