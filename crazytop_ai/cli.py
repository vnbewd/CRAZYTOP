"""CLI: chat / bench / status / ask-tests.

    python -m crazytop_ai.cli status
    python -m crazytop_ai.cli bench --runs 2
    python -m crazytop_ai.cli chat "xin chào" --session demo
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys

from .bench import DEFAULT_PROMPT, format_table, run_bench, save
from .config import RouterConfig, load_env
from .router import Router
from .types import ProviderError


async def _cmd_chat(args: argparse.Namespace) -> int:
    router = Router()
    try:
        res = await router.chat(
            args.session,
            args.text,
            system_prompt=args.system or None,
            on_token=(lambda t: print(t, end="", flush=True)) if args.stream else None,
        )
    except ProviderError as exc:
        print(f"\n[FAIL] {exc}", file=sys.stderr)
        return 1
    finally:
        await router.aclose()
    if not args.stream:
        print(res.text)
    print(
        f"\n--- {res.provider} / {res.model} | ttft {res.ttft_ms and round(res.ttft_ms)}ms"
        f" | tổng {round(res.total_ms)}ms | {res.usage.tokens_out} tok"
        f" | cắt {res.trimmed} msg"
    )
    return 0


async def _cmd_bench(args: argparse.Namespace) -> int:
    rows = await run_bench(
        RouterConfig(),
        prompt=args.prompt or DEFAULT_PROMPT,
        runs=args.runs,
        max_tokens=args.max_tokens,
        only=args.only.split(",") if args.only else None,
    )
    print(format_table(rows))
    if rows and args.save:
        print(f"\nĐã lưu: {save(rows, args.save)}")
    return 0 if any(not r["error"] for r in rows) else 1


def _cmd_status(_: argparse.Namespace) -> int:
    router = Router()
    data = router.status()
    print(f"DB: {data['db']}")
    print(f"Thứ tự sẽ thử: {' -> '.join(data['chain']) or '(rỗng)'}\n")
    for p in data["providers"]:
        state = "SẴN SÀNG" if p["ready"] else "thiếu key/tắt"
        if p["ready"] and p.get("key_source") == "process-env":
            state = "SẴN SÀNG*"
        cd = f" | cooldown {p['cooldown_s']}s" if p["cooldown_s"] else ""
        used = f"{p['used_today']}/{p['daily_limit']}" if p["daily_limit"] else str(p["used_today"])
        ttft = f"{p['ttft_ema_ms']}ms" if p["ttft_ema_ms"] else "-"
        print(
            f"{p['provider']:<10} {state:<14} model={p['model']:<28} "
            f"hôm nay={used:<8} ttft~{ttft:<9}{cd}"
        )
        if p["last_error"]:
            print(f"{'':<10} lỗi cuối: {p['last_error']}")
    if any(p.get("key_source") == "process-env" for p in data["providers"]):
        print("\n* key đang lấy từ biến môi trường của máy, không phải từ .env của dự án.")
        print("  Muốn chỉ dùng .env: thêm CRAZYTOP_ENV_STRICT=1")
    return 0


def _cmd_export(_: argparse.Namespace) -> int:
    router = Router()
    print(json.dumps({"status": router.status(), "stats": router.store.stats()}, ensure_ascii=False, indent=2))
    return 0


def main(argv: list[str] | None = None) -> int:
    load_env()
    ap = argparse.ArgumentParser(prog="crazytop_ai", description="CrazyTop AI Router")
    sub = ap.add_subparsers(dest="cmd", required=True)

    c = sub.add_parser("chat", help="gửi một câu")
    c.add_argument("text")
    c.add_argument("--session", default="cli")
    c.add_argument("--system", default="")
    c.add_argument("--stream", action="store_true")
    c.set_defaults(func=_cmd_chat)

    b = sub.add_parser("bench", help="đo tốc độ thật từng provider")
    b.add_argument("--runs", type=int, default=2)
    b.add_argument("--prompt", default="")
    b.add_argument("--max-tokens", type=int, default=300)
    b.add_argument("--only", default="", help="danh sách provider, cách nhau dấu phẩy")
    b.add_argument("--save", default="bench_result.json")
    b.set_defaults(func=_cmd_bench)

    s = sub.add_parser("status", help="xem provider nào sẵn sàng, quota hôm nay")
    s.set_defaults(func=_cmd_status)

    e = sub.add_parser("export", help="xuất JSON trạng thái + thống kê")
    e.set_defaults(func=_cmd_export)

    args = ap.parse_args(argv)
    if asyncio.iscoroutinefunction(args.func):
        return asyncio.run(args.func(args))
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
