#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""eval_v2.py — cổng chấm điểm v2 cho CRAZYTOP: rule (cũ) + giám khảo chấm nội dung.

Vì sao cần: `autotrain.py eval` chỉ đếm chữ, tìm từ khoá bắt buộc, kiểm độ dài
— nên một câu trả lời sáo rỗng vẫn được 100/100. Bản v2 chấm thêm bằng một
giám khảo LLM (4 chiều, 0-5), có cache để không trả tiền chấm lại, và trả về
điểm gộp + pass/fail cho từng đề.

Lệnh:
    python3 training/eval_v2.py run                 # chấm 200 đề qua API đang chạy
    python3 training/eval_v2.py run --limit 20      # chấm thử 20 đề
    python3 training/eval_v2.py run --driver stub --fake-judge   # thử máy, không cần mạng
    python3 training/eval_v2.py run --set-baseline  # chốt mốc so sánh
    python3 training/eval_v2.py run --strict        # tụt quá ngưỡng → exit 4
    python3 training/eval_v2.py regrade             # chấm lại bằng giám khảo hiện tại (dùng cache)
    python3 training/eval_v2.py report              # xem báo cáo lần gần nhất
    python3 training/eval_v2.py cache stats|prune --days 90|clear
    python3 training/eval_v2.py selftest

Nguyên tắc: KHÔNG chạm data/, không sửa autotrain.py. Chỉ đọc/ghi trong
training/state/ (trừ khi bạn đổi biến môi trường AUTOTRAIN_STATE / JUDGE_CACHE).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import unicodedata
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Sequence

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import judge as J  # noqa: E402

try:
    import autotrain as at  # noqa: E402
except Exception as exc:  # pragma: no cover - chỉ xảy ra khi thiếu autotrain.py
    at = None  # type: ignore[assignment]
    _AT_ERR = exc

ROOT = HERE.parent
TRAINING = ROOT / "training"
STATE_DIR = Path(os.getenv("AUTOTRAIN_STATE", str(TRAINING / "state")))
ENV_FILE = Path(os.getenv("AUTOTRAIN_ENV") or str(ROOT / ".env"))
JUDGE_CACHE_PATH = Path(os.getenv("JUDGE_CACHE", str(STATE_DIR / "judge_cache.sqlite3")))
LATEST_FILE = STATE_DIR / "eval-v2-latest.json"

DEFAULT_W_RULE = 0.4
DEFAULT_W_JUDGE = 0.6
DEFAULT_MIN_SCORE = 70.0
DEFAULT_STRICT_THRESHOLD = 3.0


def _require_autotrain() -> None:
    if at is None:
        raise SystemExit(
            "Không import được training/autotrain.py — eval_v2.py phải nằm cùng thư mục "
            f"với autotrain.py. Lỗi: {_AT_ERR}"
        )


def _now() -> str:
    return at.now() if at is not None else ""


def _write_json(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def _nfc(s: str) -> str:
    return unicodedata.normalize("NFC", s or "")


# ------------------------------------------------------------------ giám khảo giả (thử máy)


def _size_words(text: str) -> int:
    """Độ dài quy đổi: chữ Hán/Nhật không có dấu cách → tính ~1 từ / 2 ký tự."""
    t = text or ""
    cjk = sum(1 for ch in t if "\u4e00" <= ch <= "\u9fff")
    if cjk >= 4:
        return int(cjk / 2 + len(t.split()))
    return len(t.split())


class FakeJudge:
    """Giám khảo giả cho `--fake-judge` / selftest: chấm theo độ dài câu trả lời.

    Không gọi mạng, không tốn tiền. Dùng để kiểm luồng chạy, không dùng để đánh giá thật.
    """

    class _Cfg:
        provider = "fake"
        model = "fake-judge"
        price_in_per_m = 0.0
        price_out_per_m = 0.0

    def __init__(self) -> None:
        self.config = self._Cfg()
        self.calls = 0
        self.cache_hits = 0
        self.errors = 0
        self.tokens_in = 0
        self.tokens_out = 0

    def cost_usd(self) -> float:
        return 0.0

    def grade(self, item: dict, answer: str) -> dict[str, Any]:
        self.calls += 1
        words = _size_words(answer)
        low = J.score_from_dims(
            {
                "relevance": 4 if words >= 20 else 1,
                "quality": 4 if words >= 40 else 1,
                "expertise": 4 if words >= 20 else 1,
                "format": 4 if words >= 10 else 0,
            }
        )
        hf: list[str] = []
        if words < 3:
            hf.append("empty")
            low = 0.0
        return {
            "dims": {"relevance": 4, "quality": 4, "expertise": 4, "format": 4},
            "score": low,
            "verdict": "pass" if low >= 70 else "fail",
            "hard_fail": hf,
            "issues": [] if low >= 70 else ["câu trả lời quá ngắn"],
            "fix": "",
            "cached": False,
        }


# ------------------------------------------------------------------ gọi bot


def _answer_for(item: dict, driver: str, model: str | None, api: str, token: str,
                timeout: float, stub_quality: str) -> str:
    if driver == "stub":
        return at.stub_answer(item, stub_quality)
    return at.call_api(api, token, model, item, timeout)


def _rule_score(item: dict, answer: str) -> dict:
    """Dùng đúng bộ chấm cũ của autotrain để không lệch thang với eval v1."""
    res = at.score_item(item, answer)
    return res


def _gate_item(item: dict, rule: dict, jres: dict | None, final: float, min_score: float) -> bool:
    if rule.get("failed"):
        # lỗi luật cứng: rỗng / sai ngôn ngữ → luôn trượt
        if any(f in ("non_empty", "lang") for f in rule["failed"]):
            return False
    if jres and jres.get("hard_fail"):
        if any(h in ("empty", "wrong_lang", "off_topic") for h in jres["hard_fail"]):
            return False
    return final >= min_score


def _judge_status(jres: dict | None) -> str:
    if jres is None:
        return "skipped"
    if jres.get("score") is None:
        return "error"
    return "ok"


def evaluate(
    items: list[dict],
    *,
    driver: str,
    model: str | None,
    api: str,
    token: str,
    timeout: float,
    stub_quality: str,
    judge_obj: Any | None,
    workers: int = 4,
    w_rule: float = DEFAULT_W_RULE,
    w_judge: float = DEFAULT_W_JUDGE,
    min_score: float = DEFAULT_MIN_SCORE,
    progress: bool = True,
) -> dict[str, Any]:
    """Chạy 1 lượt chấm: sinh câu trả lời → luật → giám khảo → gộp điểm."""
    _require_autotrain()
    rows: list[dict] = []
    total = len(items)

    for idx, item in enumerate(items, 1):
        answer = _answer_for(item, driver, model, api, token, timeout, stub_quality)
        rule = _rule_score(item, answer)
        rows.append({"item": item, "answer": answer, "rule": rule})
        if progress and total >= 30 and idx % 25 == 0:
            print(f"  … đã có câu trả lời {idx}/{total}", file=sys.stderr)

    # giám khảo (song song, giữ nguyên thứ tự)
    if judge_obj is not None and workers > 1 and len(rows) > 1:
        with ThreadPoolExecutor(max_workers=max(1, min(workers, 8))) as ex:
            jres_list = list(ex.map(lambda r: judge_obj.grade(r["item"], r["answer"]), rows))
    elif judge_obj is not None:
        jres_list = [judge_obj.grade(r["item"], r["answer"]) for r in rows]
    else:
        jres_list = [None] * len(rows)

    out_items: list[dict] = []
    for r, jres in zip(rows, jres_list):
        item, answer, rule = r["item"], r["answer"], r["rule"]
        rs = float(rule.get("score") or 0.0)
        jscore = None
        if jres is not None and jres.get("score") is not None:
            jscore = float(jres["score"])
        if jscore is None:
            final = round(rs, 1)
        else:
            final = round(w_rule * rs + w_judge * jscore, 1)
        passed = _gate_item(item, rule, jres, final, min_score)
        out_items.append(
            {
                "id": item.get("id", "?"),
                "task": item.get("task", "other"),
                "lang": item.get("lang", "vi"),
                "prompt": item.get("prompt", ""),
                "answer": answer,
                "rule_score": round(rs, 1),
                "rule_checks": rule.get("checks", {}),
                "rule_failed": rule.get("failed", []),
                "judge_score": jscore,
                "judge_status": _judge_status(jres),
                "judge_dims": (jres or {}).get("dims") or {},
                "judge_verdict": (jres or {}).get("verdict", ""),
                "judge_hard_fail": (jres or {}).get("hard_fail", []),
                "judge_issues": (jres or {}).get("issues", []),
                "judge_fix": (jres or {}).get("fix", ""),
                "judge_error": (jres or {}).get("error"),
                "judge_cached": bool((jres or {}).get("cached")),
                "final_score": final,
                "passed": bool(passed),
                "words": len(answer.split()),
            }
        )

    n = len(out_items)
    judged = [x for x in out_items if x["judge_score"] is not None]
    by_task: dict[str, list[float]] = defaultdict(list)
    by_lang: dict[str, list[float]] = defaultdict(list)
    by_task_pass: dict[str, list[bool]] = defaultdict(list)
    by_lang_pass: dict[str, list[bool]] = defaultdict(list)
    hard_counter: Counter = Counter()
    issue_counter: Counter = Counter()
    for x in out_items:
        by_task[x["task"]].append(x["final_score"])
        by_lang[x["lang"]].append(x["final_score"])
        by_task_pass[x["task"]].append(x["passed"])
        by_lang_pass[x["lang"]].append(x["passed"])
        for h in x["judge_hard_fail"]:
            hard_counter[h] += 1
        for iss in x["judge_issues"]:
            issue_counter[iss[:80]] += 1

    def _avg(v: list[float]) -> float:
        return round(sum(v) / len(v), 1) if v else 0.0

    def _rate(v: list[bool]) -> float:
        return round(100.0 * sum(1 for b in v if b) / len(v), 1) if v else 0.0

    summary_judge = None
    if judge_obj is not None:
        if isinstance(judge_obj, FakeJudge):
            summary_judge = {
                "provider": "fake", "model": "fake-judge", "rubric_version": J.RUBRIC_VERSION,
                "calls": judge_obj.calls, "cache_hits": 0, "errors": 0,
                "tokens_in": 0, "tokens_out": 0, "cost_usd": 0.0,
            }
        else:
            summary_judge = J.summarize_judge_run(judge_obj)

    result = {
        "eval_version": "v2",
        "at": _now(),
        "driver": driver,
        "model": model,
        "stub_quality": stub_quality if driver == "stub" else None,
        "n": n,
        "score": _avg([x["final_score"] for x in out_items]),
        "rule_score": _avg([x["rule_score"] for x in out_items]),
        "judge_score": _avg([float(x["judge_score"]) for x in judged]) if judged else None,
        "judged_n": len(judged),
        "judge_missing": sum(1 for x in out_items if x["judge_score"] is None and judge_obj is not None),
        "pass_rate": _rate([x["passed"] for x in out_items]),
        "passed_n": sum(1 for x in out_items if x["passed"]),
        "by_task": {k: _avg(v) for k, v in sorted(by_task.items())},
        "by_task_pass": {k: _rate(v) for k, v in sorted(by_task_pass.items())},
        "by_lang": {k: _avg(v) for k, v in sorted(by_lang.items())},
        "by_lang_pass": {k: _rate(v) for k, v in sorted(by_lang_pass.items())},
        "hard_fail": dict(hard_counter.most_common()),
        "top_issues": [list(t) for t in issue_counter.most_common(10)],
        "weights": {"rule": w_rule, "judge": w_judge},
        "min_score": min_score,
        "judge": summary_judge,
        "items": out_items,
    }
    return result


# ------------------------------------------------------------------ CLI: run


def _select_items(args: argparse.Namespace) -> list[dict]:
    items = at.load_golden()
    only = (args.only or "").strip()
    if only:
        keep = {k.strip() for k in only.split(",") if k.strip()}
        items = [it for it in items if it.get("task") in keep or it.get("id") in keep]
    if args.limit and args.limit > 0:
        items = items[: args.limit]
    return items


def _make_judge(args: argparse.Namespace) -> Any | None:
    if args.fake_judge:
        return FakeJudge()
    if args.no_judge:
        return None
    env = J.parse_env_file(ENV_FILE)
    cfg = J.resolve_judge_config(
        env,
        provider=args.judge_provider or None,
        model=args.judge_model or None,
        url=args.judge_url or None,
        api_key=args.judge_api_key or None,
        timeout=args.judge_timeout or None,
    )
    if cfg is None:
        print(
            "Không tìm thấy máy chấm: cần JUDGE_PROVIDER hoặc ít nhất một key "
            "(GEMINI_API_KEY / GROQ_API_KEY / CEREBRAS_API_KEY / DEEPSEEK_API_KEY…) trong .env.\n"
            "  · Tạm chấm bằng luật cũ: thêm --no-judge\n"
            "  · Thử máy không cần mạng: --driver stub --fake-judge",
            file=sys.stderr,
        )
        raise SystemExit(3)
    cache = J.JudgeCache(JUDGE_CACHE_PATH)
    return J.Judge(config=cfg, cache=cache, max_calls=args.max_calls)


def _print_summary(res: dict, delta: float | None, baseline: float | None, out_file: Path) -> None:
    print(
        f"EVAL v2 · {res['score']}/100 · {res['n']} đề · "
        f"luật {res['rule_score']} · giám khảo {res['judge_score']} · "
        f"đạt {res['pass_rate']}% ({res['passed_n']}/{res['n']})"
    )
    if res.get("by_task"):
        print("  theo loại việc:", ", ".join(f"{k}={v}" for k, v in res["by_task"].items()))
    if res.get("by_lang"):
        print("  theo ngôn ngữ:", ", ".join(f"{k}={v}" for k, v in res["by_lang"].items()))
    if res.get("hard_fail"):
        print("  lỗi cứng:", res["hard_fail"])
    if res.get("top_issues"):
        print("  lỗi hay gặp nhất:")
        for msg, cnt in res["top_issues"][:5]:
            print(f"    - ({cnt}) {msg}")
    j = res.get("judge") or {}
    if j:
        print(
            f"  giám khảo: {j.get('provider')} · {j.get('model')} · "
            f"gọi {j.get('calls')} · cache {j.get('cache_hits')} · lỗi {j.get('errors')} · "
            f"token {j.get('tokens_in')}/{j.get('tokens_out')}"
            + (f" · ~${j.get('cost_usd')}" if j.get("price_in_per_m") or j.get("cost_usd") else "")
        )
    if delta is not None:
        print(f"  so baseline {baseline}: {delta:+}")
    print(f"  chi tiết: {out_file}")


def cmd_run(args: argparse.Namespace) -> int:
    _require_autotrain()
    items = _select_items(args)
    if not items:
        print("Không có đề nào khớp bộ lọc.")
        return 2
    if len(items) < 50 and not args.limit:
        print(
            f"\n⚠️  Bộ đề chỉ có {len(items)} mục — nếu bạn CHƯA đắp gói log-v2 "
            "(bộ 200 đề) thì giải nén nó trước, không thì điểm so với thang 19 đề cũ.\n",
            file=sys.stderr,
        )
    judge_obj = _make_judge(args)

    res = evaluate(
        items,
        driver=args.driver,
        model=args.model,
        api=args.api,
        token=args.token or os.getenv("CRAZYTOP_TOKEN", ""),
        timeout=args.timeout,
        stub_quality=args.stub_quality,
        judge_obj=judge_obj,
        workers=args.workers,
        w_rule=args.w_rule,
        w_judge=args.w_judge,
        min_score=args.min_score,
        progress=not args.quiet,
    )

    STATE_DIR.mkdir(parents=True, exist_ok=True)
    out_file = Path(args.out) if args.out else STATE_DIR / f"eval-v2-{at.stamp()}.json"
    _write_json(out_file, res)
    if not args.no_latest:
        _write_json(LATEST_FILE, res)

    st = at.load_state()
    baseline = st.get("baseline_v2_score")
    delta = None if baseline is None else round(res["score"] - baseline, 1)
    st["last_eval_v2"] = {
        k: res[k] for k in ("at", "driver", "model", "score", "rule_score", "judge_score",
                            "n", "pass_rate", "by_task", "by_lang")
    }
    if args.set_baseline or baseline is None:
        st["baseline_v2_score"] = res["score"]
        st["baseline_v2"] = {
            "at": _now(), "model": args.model, "score": res["score"],
            "n": res["n"], "judge": (res.get("judge") or {}).get("model"),
        }
        baseline = res["score"]
        delta = 0.0
    st.setdefault("history", []).append(
        {"cmd": "eval-v2", "at": _now(), "score": res["score"], "model": args.model}
    )
    at.save_state(st)

    if args.json:
        print(json.dumps({k: v for k, v in res.items() if k != "items"} | {
            "baseline": baseline, "delta": delta, "file": str(out_file)}, ensure_ascii=False, indent=2))
    else:
        _print_summary(res, delta, baseline, out_file)

    if args.strict and delta is not None and delta < -(args.threshold):
        print(f"TRƯỢT CỔNG: tụt {abs(delta)} điểm > ngưỡng {args.threshold}")
        return 4
    return 0


# ------------------------------------------------------------------ CLI: regrade


def cmd_regrade(args: argparse.Namespace) -> int:
    _require_autotrain()
    path = Path(args.file) if args.file else LATEST_FILE
    data = _read_json(path)
    if not data or not data.get("items"):
        print(f"Không có dữ liệu để chấm lại: {path}")
        return 2
    args.fake_judge = getattr(args, "fake_judge", False)
    judge_obj = _make_judge(args)
    if judge_obj is None:
        print("Cần máy chấm để chấm lại (hoặc --fake-judge).")
        return 3

    items = []
    for row in data["items"]:
        items.append(
            {
                "id": row.get("id"),
                "task": row.get("task", "other"),
                "lang": row.get("lang", "vi"),
                "prompt": row.get("prompt", ""),
                "needs": [],
            }
        )
    answers = [row.get("answer", "") for row in data["items"]]

    if args.workers and args.workers > 1:
        with ThreadPoolExecutor(max_workers=max(1, min(args.workers, 8))) as ex:
            jres_list = list(ex.map(lambda p: judge_obj.grade(p[0], p[1]), zip(items, answers)))
    else:
        jres_list = [judge_obj.grade(it, a) for it, a in zip(items, answers)]

    for idx, (row, jres) in enumerate(zip(data["items"], jres_list)):
        jscore = None if (jres or {}).get("score") is None else float(jres["score"])
        rs = float(row.get("rule_score") or 0.0)
        row["judge_score"] = jscore
        row["judge_status"] = _judge_status(jres)
        row["judge_dims"] = (jres or {}).get("dims") or {}
        row["judge_verdict"] = (jres or {}).get("verdict", "")
        row["judge_hard_fail"] = (jres or {}).get("hard_fail", [])
        row["judge_issues"] = (jres or {}).get("issues", [])
        row["judge_fix"] = (jres or {}).get("fix", "")
        row["judge_error"] = (jres or {}).get("error")
        row["judge_cached"] = bool((jres or {}).get("cached"))
        row["final_score"] = round(
            args.w_rule * rs + args.w_judge * jscore, 1
        ) if jscore is not None else round(rs, 1)
        row["passed"] = bool(_gate_item(items[idx], {
            "failed": row.get("rule_failed", []) or []
        }, jres, row["final_score"], args.min_score))

    # tính lại tổng hợp nhẹ
    rows = data["items"]
    n = len(rows)
    judged = [r for r in rows if r["judge_score"] is not None]
    data["score"] = round(sum(r["final_score"] for r in rows) / max(1, n), 1)
    data["rule_score"] = round(sum(float(r["rule_score"]) for r in rows) / max(1, n), 1)
    data["judge_score"] = round(sum(r["judge_score"] for r in judged) / len(judged), 1) if judged else None
    data["pass_rate"] = round(100.0 * sum(1 for r in rows if r["passed"]) / max(1, n), 1)
    data["passed_n"] = sum(1 for r in rows if r["passed"])
    data["regraded_at"] = _now()
    data["judge"] = (
        {"provider": "fake", "model": "fake-judge"} if isinstance(judge_obj, FakeJudge)
        else J.summarize_judge_run(judge_obj)
    )
    by_task: dict[str, list[float]] = defaultdict(list)
    by_lang: dict[str, list[float]] = defaultdict(list)
    for r in rows:
        by_task[r["task"]].append(r["final_score"])
        by_lang[r["lang"]].append(r["final_score"])
    data["by_task"] = {k: round(sum(v) / len(v), 1) for k, v in sorted(by_task.items())}
    data["by_lang"] = {k: round(sum(v) / len(v), 1) for k, v in sorted(by_lang.items())}

    _write_json(path, data)
    if not args.no_latest:
        _write_json(LATEST_FILE, data)
    _print_summary(data, None, None, path)
    return 0


# ------------------------------------------------------------------ CLI: report


def cmd_report(args: argparse.Namespace) -> int:
    path = Path(args.file) if args.file else LATEST_FILE
    data = _read_json(path)
    if not data:
        print(f"Chưa có kết quả eval v2 ({path}). Chạy: python3 training/eval_v2.py run")
        return 2
    if args.json:
        print(json.dumps({k: v for k, v in data.items() if k != "items"}, ensure_ascii=False, indent=2))
        return 0

    print(f"Báo cáo eval v2 · {data.get('at')} · {data.get('n')} đề · model {data.get('model')}")
    print(f"  điểm gộp {data.get('score')}/100  (luật {data.get('rule_score')} · giám khảo {data.get('judge_score')})")
    print(f"  đạt cổng {data.get('pass_rate')}% ({data.get('passed_n')}/{data.get('n')})")
    j = data.get("judge") or {}
    if j:
        print(f"  giám khảo: {j.get('provider')}/{j.get('model')} · call {j.get('calls')} · cache {j.get('cache_hits')} · lỗi {j.get('errors')}")
    print("\n  Loại việc                 điểm   đạt%")
    for task, sc in (data.get("by_task") or {}).items():
        pr = (data.get("by_task_pass") or {}).get(task, 0.0)
        print(f"  {task:<24} {sc:>6} {pr:>6}")
    print("\n  Ngôn ngữ                  điểm   đạt%")
    for lang, sc in (data.get("by_lang") or {}).items():
        pr = (data.get("by_lang_pass") or {}).get(lang, 0.0)
        print(f"  {lang:<24} {sc:>6} {pr:>6}")
    if data.get("hard_fail"):
        print("\n  Lỗi cứng:", data["hard_fail"])
    if data.get("top_issues"):
        print("\n  Lỗi hay gặp:")
        for msg, cnt in data["top_issues"][:10]:
            print(f"    - ({cnt}) {msg}")

    worst = sorted(data.get("items", []), key=lambda r: r.get("final_score", 0))[: (args.worst or 8)]
    if worst:
        print(f"\n  {len(worst)} đề điểm thấp nhất:")
        for r in worst:
            print(
                f"    {r['id']:<26} {r.get('final_score')} "
                f"(luật {r.get('rule_score')} · GK {r.get('judge_score')}) "
                f"· {(r.get('judge_issues') or [''])[0][:70]}"
            )
    return 0


# ------------------------------------------------------------------ CLI: cache


def cmd_cache(args: argparse.Namespace) -> int:
    cache = J.JudgeCache(JUDGE_CACHE_PATH)
    act = args.action or "stats"
    if act == "stats":
        print(json.dumps(cache.stats(), ensure_ascii=False, indent=2))
        return 0
    if act == "prune":
        n = cache.prune(args.days)
        print(f"Đã xoá {n} dòng cache cũ hơn {args.days} ngày.")
        return 0
    if act == "clear":
        if not args.yes:
            print("Thêm --yes nếu thật sự muốn xoá toàn bộ cache giám khảo (lần sau sẽ tốn tiền chấm lại).")
            return 2
        n = cache.clear()
        print(f"Đã xoá {n} dòng cache.")
        return 0
    print("Dùng: cache stats | prune --days 90 | clear --yes")
    return 2


# ------------------------------------------------------------------ CLI: selftest


def cmd_selftest(args: argparse.Namespace) -> int:
    _require_autotrain()
    checks: list[tuple[str, bool]] = []

    js = J.judge_selftest()
    checks.append(("đọc JSON giám khảo (kể cả trong ```)", js["ok"]))

    items = [
        {"id": "t1", "task": "qa_summary", "lang": "vi", "prompt": "pressing cao là gì?",
         "needs": ["pressing"], "forbid_openings": True, "min_words": 20},
        {"id": "t2", "task": "qa_summary", "lang": "vi", "prompt": "pressing cao là gì?",
         "needs": ["pressing"], "forbid_openings": True, "min_words": 20},
    ]
    res_good = evaluate(items, driver="stub", model=None, api="", token="", timeout=5,
                        stub_quality="good", judge_obj=FakeJudge(), workers=1, progress=False)
    res_bad = evaluate(items, driver="stub", model=None, api="", token="", timeout=5,
                       stub_quality="bad", judge_obj=FakeJudge(), workers=1, progress=False)
    checks.append(("câu trả lời tốt → điểm cao + đạt cổng", res_good["score"] > 60 and res_good["pass_rate"] > 0))
    checks.append(("câu trả lời rác → điểm thấp + trượt cổng", res_bad["score"] < 40 and res_bad["pass_rate"] == 0.0))

    j = J.JudgeConfig(provider="x", model="m", url="http://127.0.0.1:1/none", api_key="k", timeout=2, retries=0)
    cache = J.JudgeCache(Path("/tmp/evalv2_selftest_cache.sqlite3"))
    cache.clear()
    jj = J.Judge(config=j, cache=cache)
    out = jj.grade(items[0], "pressing cao là dồn người lên sân đối phương để đoạt bóng sớm")
    checks.append(("mạng chết → trả lỗi, không sập", out.get("score") is None and bool(out.get("error"))))
    checks.append(("cache rỗng sau lỗi", J.JudgeCache(Path("/tmp/evalv2_selftest_cache.sqlite3")).stats()["n"] == 0))

    cfg = J.resolve_judge_config({"GEMINI_API_KEY": "x", "GEMINI_MODEL": "m1"}, provider="auto", use_os_env=False)
    checks.append(("tự dò nhà cung cấp từ .env", bool(cfg) and cfg.provider == "gemini" and cfg.model == "m1"))
    cfg2 = J.resolve_judge_config({}, provider="auto", use_os_env=False)
    checks.append(("không có key → None (không dựng bừa)", cfg2 is None))

    ok = all(v for _, v in checks)
    for name, v in checks:
        print(f"  [{'ok' if v else 'FAIL'}] {name}")
    print("SELFTEST", "OK" if ok else "FAIL")
    return 0 if ok else 1


# ------------------------------------------------------------------ CLI: parser


def add_judge_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--no-judge", action="store_true", help="chỉ chấm bằng luật cũ, không gọi giám khảo")
    p.add_argument("--fake-judge", action="store_true", help="giám khảo giả (thử máy, offline)")
    p.add_argument("--judge-provider", default="", help="gemini|groq|cerebras|deepseek|mistral|openai|ollama|custom")
    p.add_argument("--judge-model", default="")
    p.add_argument("--judge-url", default="")
    p.add_argument("--judge-api-key", default="")
    p.add_argument("--judge-timeout", type=float, default=0.0)
    p.add_argument("--workers", type=int, default=4)
    p.add_argument("--max-calls", type=int, default=0, help="trần số lần gọi giám khảo trong lượt này (0 = không trần)")


def add_scoring_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--w-rule", type=float, default=DEFAULT_W_RULE)
    p.add_argument("--w-judge", type=float, default=DEFAULT_W_JUDGE)
    p.add_argument("--min-score", type=float, default=DEFAULT_MIN_SCORE, help="ngưỡng đạt mỗi đề")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="eval_v2", description="Cổng chấm điểm v2 cho CRAZYTOP (rule + giám khảo)")
    sub = p.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("run", help="sinh câu trả lời + chấm bằng luật + giám khảo")
    r.add_argument("--driver", choices=("api", "stub"), default="api")
    r.add_argument("--model", default=None)
    r.add_argument("--api", default=os.getenv("AI_URL", "http://127.0.0.1:8100"))
    r.add_argument("--token", default="")
    r.add_argument("--timeout", type=float, default=120.0)
    r.add_argument("--stub-quality", choices=("good", "bad"), default="good")
    r.add_argument("--only", default="", help="lọc task hoặc id (dấu phẩy)")
    r.add_argument("--limit", type=int, default=0)
    r.add_argument("--out", default="")
    r.add_argument("--no-latest", action="store_true")
    r.add_argument("--set-baseline", action="store_true")
    r.add_argument("--strict", action="store_true")
    r.add_argument("--threshold", type=float, default=DEFAULT_STRICT_THRESHOLD)
    r.add_argument("--json", action="store_true")
    r.add_argument("--quiet", action="store_true")
    add_judge_args(r)
    add_scoring_args(r)
    r.set_defaults(func=cmd_run)

    g = sub.add_parser("regrade", help="chấm lại bản kết quả đã có (dùng cache, không gọi lại bot)")
    g.add_argument("--file", default="")
    g.add_argument("--no-latest", action="store_true")
    add_judge_args(g)
    add_scoring_args(g)
    g.set_defaults(func=cmd_regrade)

    rep = sub.add_parser("report", help="xem báo cáo lần gần nhất")
    rep.add_argument("--file", default="")
    rep.add_argument("--worst", type=int, default=8)
    rep.add_argument("--json", action="store_true")
    rep.set_defaults(func=cmd_report)

    c = sub.add_parser("cache", help="cache giám khảo: stats | prune --days N | clear --yes")
    c.add_argument("action", nargs="?", default="stats", choices=("stats", "prune", "clear"))
    c.add_argument("--days", type=float, default=90)
    c.add_argument("--yes", action="store_true")
    c.set_defaults(func=cmd_cache)

    s = sub.add_parser("selftest", help="kiểm nội bộ, không cần mạng")
    s.set_defaults(func=cmd_selftest)
    return p


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return int(args.func(args) or 0)


if __name__ == "__main__":
    sys.exit(main())
