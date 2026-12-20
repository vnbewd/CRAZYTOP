"""Benchmark thật: đo TTFT (thời gian tới chữ đầu) và tok/s của từng provider.

Không đoán. Chạy trên máy bạn, ra số thật, rồi router tự xếp hạng theo số đó.

    python -m crazytop_ai.cli bench
    python -m crazytop_ai.cli bench --runs 3 --prompt "Viết hàm Python kiểm tra số nguyên tố"
"""
from __future__ import annotations

import asyncio
import json
import statistics
import time
from dataclasses import dataclass, field
from typing import Any

from .config import RouterConfig
from .providers import build
from .providers.base import ClientPool

DEFAULT_PROMPT = (
    "Giải thích ngắn gọn (khoảng 120 từ) vì sao nên dùng nhiều nhà cung cấp AI "
    "thay vì phụ thuộc một cái. Trả lời bằng tiếng Việt."
)


@dataclass
class BenchRow:
    provider: str
    model: str
    runs: int = 0
    ttft_ms: list[float] = field(default_factory=list)
    total_ms: list[float] = field(default_factory=list)
    tps: list[float] = field(default_factory=list)
    tokens_out: int = 0
    error: str = ""

    def summary(self) -> dict[str, Any]:
        def med(xs: list[float]) -> float | None:
            return round(statistics.median(xs), 1) if xs else None

        return {
            "provider": self.provider,
            "model": self.model,
            "runs": self.runs,
            "ttft_ms": med(self.ttft_ms),
            "total_ms": med(self.total_ms),
            "tokens_per_second": med(self.tps),
            "tokens_out": self.tokens_out,
            "error": self.error,
        }


async def bench_provider(name: str, cfg, prompt: str, runs: int, max_tokens: int) -> BenchRow:
    row = BenchRow(provider=name, model=cfg.model)
    prov = build(cfg)
    for _ in range(runs):
        t0 = time.perf_counter()
        try:
            text, usage, ttft = await prov.chat(
                [{"role": "user", "content": prompt}],
                temperature=0.3,
                max_tokens=max_tokens,
                on_token=None,
            )
        except Exception as exc:  # ghi lỗi thật, không nuốt
            row.error = str(exc)[:200]
            continue
        total = (time.perf_counter() - t0) * 1000
        out = usage.tokens_out or max(1, len(text) // 3)
        row.runs += 1
        row.tokens_out = out
        if ttft:
            row.ttft_ms.append(ttft)
        row.total_ms.append(total)
        if total > 0:
            row.tps.append(out / (total / 1000))
    return row


async def run_bench(
    cfg: RouterConfig | None = None,
    *,
    prompt: str = DEFAULT_PROMPT,
    runs: int = 2,
    max_tokens: int = 300,
    only: list[str] | None = None,
    concurrency: bool = True,
) -> list[dict[str, Any]]:
    cfg = cfg or RouterConfig()
    targets = [
        (n, p)
        for n, p in cfg.providers.items()
        if p.ready and (not only or n in only)
    ]
    if not targets:
        return []

    if concurrency:
        rows = await asyncio.gather(
            *(bench_provider(n, p, prompt, runs, max_tokens) for n, p in targets)
        )
    else:
        rows = []
        for n, p in targets:
            rows.append(await bench_provider(n, p, prompt, runs, max_tokens))

    await ClientPool.aclose_all()
    out = [r.summary() for r in rows]
    # nhanh nhất lên đầu, lỗi xuống cuối
    out.sort(key=lambda r: (r["error"] != "", r["ttft_ms"] or 10**9))
    return out


def format_table(rows: list[dict[str, Any]]) -> str:
    if not rows:
        return "Không có provider nào sẵn sàng (chưa có API key trong .env)."
    head = f"{'PROVIDER':<12}{'TTFT(ms)':>10}{'TOTAL(ms)':>11}{'tok/s':>8}{'tok':>6}  MODEL / LỖI"
    lines = [head, "-" * len(head)]
    for r in rows:
        note = r["model"] if not r["error"] else f"LỖI: {r['error'][:60]}"
        lines.append(
            f"{r['provider']:<12}"
            f"{(r['ttft_ms'] if r['ttft_ms'] is not None else '-'):>10}"
            f"{(r['total_ms'] if r['total_ms'] is not None else '-'):>11}"
            f"{(r['tokens_per_second'] if r['tokens_per_second'] is not None else '-'):>8}"
            f"{r['tokens_out']:>6}  {note}"
        )
    return "\n".join(lines)


def save(rows: list[dict[str, Any]], path: str = "bench_result.json") -> str:
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"generated_at": time.strftime("%Y-%m-%d %H:%M:%S"), "results": rows}, f,
                  ensure_ascii=False, indent=2)
    return path
