# -*- coding: utf-8 -*-
"""Ring 2.5 — BRAIN: ghép CRAZYTOP (Ring 0/1/3) với router đa nhà cung cấp.

Trước đây app/server.py gọi thẳng Ollama. Giờ mọi lượt gọi model đi qua đây:

    _prepare()  →  Ring 0 + Ring 1 + Ring 3  →  brain.complete() / brain.stream()
                                                        ├── CLOUD: groq → cerebras → gemini → …
                                                        └── LOCAL: ollama (fallback cuối)
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from contextlib import aclosing
from typing import Any, AsyncIterator, Callable

log = logging.getLogger("crazytop.brain")

TOOL_TAG = "[TOOL:"
MAX_TOOL_TAG = 4000
DEFAULT_LOCAL_MODEL = os.getenv("MODEL_SMALL", "qwen2.5:3b")
DEFAULT_STOP_SEQUENCES = [
    "\n- người dùng:",
    "\nnguoi dung:",
    "\nUser:",
    "\n- bạn:",
    "\nAssistant:",
]


def _skip_ws(text: str, i: int) -> int:
    n = len(text)
    while i < n and text[i] in " \t\r\n":
        i += 1
    return i


def _read_json_object(text: str, i: int) -> tuple[dict | None, int]:
    n = len(text)
    depth = 0
    in_str = False
    esc = False
    start = i
    while i < n:
        ch = text[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
        else:
            if ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    raw = text[start : i + 1]
                    try:
                        obj = json.loads(raw)
                    except json.JSONDecodeError:
                        try:
                            obj = json.loads(re.sub(r",\s*([}\]])", r"\1", raw))
                        except json.JSONDecodeError:
                            return None, i + 1
                    return (obj if isinstance(obj, dict) else None), i + 1
        i += 1
    return None, n


def extract_tool_calls(text: str) -> tuple[str, list[dict[str, Any]]]:
    if not text or TOOL_TAG not in text:
        return (text or "").strip(), []

    out: list[str] = []
    calls: list[dict[str, Any]] = []
    i = 0
    n = len(text)

    while i < n:
        j = text.find(TOOL_TAG, i)
        if j == -1:
            out.append(text[i:])
            break
        out.append(text[i:j])
        k = _skip_ws(text, j + len(TOOL_TAG))

        s = k
        while k < n and (text[k].isalnum() or text[k] in "_-.@"):
            k += 1
        name = text[s:k]
        if not name:
            out.append(text[j])
            i = j + 1
            continue

        k = _skip_ws(text, k)
        args: dict[str, Any] = {}
        if k < n and text[k] == "{":
            got, k = _read_json_object(text, k)
            args = got or {}

        k = _skip_ws(text, k)
        if k < n and text[k] == "]":
            k += 1
        calls.append({"type": "function", "function": {"name": name, "arguments": args}})
        i = k

    return "".join(out).strip(), calls


class ToolStreamFilter:
    def __init__(self) -> None:
        self.buf = ""
        self.dropped = False

    def feed(self, piece: str) -> str:
        if not piece:
            return ""
        self.buf += piece
        out: list[str] = []

        while self.buf:
            i = self.buf.find("[")
            if i == -1:
                out.append(self.buf)
                self.buf = ""
                break
            if i > 0:
                out.append(self.buf[:i])
                self.buf = self.buf[i:]
                continue

            if len(self.buf) < len(TOOL_TAG):
                if TOOL_TAG.startswith(self.buf):
                    break
                out.append(self.buf[0])
                self.buf = self.buf[1:]
                continue

            if not self.buf.startswith(TOOL_TAG):
                out.append(self.buf[0])
                self.buf = self.buf[1:]
                continue

            j = self.buf.find("]")
            if j == -1:
                if len(self.buf) > MAX_TOOL_TAG:
                    self.buf = ""
                    self.dropped = True
                break
            self.buf = self.buf[j + 1 :]
            self.dropped = True

        return "".join(out)

    def flush(self) -> str:
        rest, self.buf = self.buf, ""
        return rest


def trim_self_chat(text: str) -> str:
    """Cắt phần đuôi nếu model tự đóng vai lượt hỏi/đáp kế tiếp."""
    if not text:
        return ""
    cut_pos = len(text)
    for marker in DEFAULT_STOP_SEQUENCES:
        idx = text.find(marker)
        if idx != -1 and idx < cut_pos:
            cut_pos = idx
    return text[:cut_pos].strip()


def build_tool_protocol(tool_specs: list[dict[str, Any]] | None) -> str:
    if not tool_specs:
        return ""
    lines = [
        "",
        "## GIAO THỨC GỌI CÔNG CỤ (chế độ cloud)",
        "Bạn đang chạy qua API đa nhà cung cấp, nên KHÔNG có function calling gốc.",
        "Khi thật sự cần dữ kiện bên ngoài, hãy xuất ĐÚNG MỘT dòng, không giải thích gì thêm:",
        "",
        '[TOOL: tên_công_cụ {"tham_số": "giá_trị"}]',
        "",
        "Rồi DỪNG lại — hệ thống sẽ chạy công cụ và trả kết quả cho bạn ở lượt sau.",
        "Công cụ có sẵn:",
    ]
    for spec in tool_specs:
        fn = (spec or {}).get("function") or {}
        name = fn.get("name")
        if not name:
            continue
        desc = (fn.get("description") or "").strip().split("\n")[0][:160]
        props = ((fn.get("parameters") or {}).get("properties") or {}).keys()
        lines.append(f"- {name}({', '.join(props)}) — {desc}")
    lines += [
        "",
        "Luật: tối đa 1 công cụ mỗi lượt; không bịa tên công cụ ngoài danh sách;",
        "nếu không cần dữ kiện bên ngoài thì trả lời luôn, đừng gọi cho có.",
    ]
    return "\n".join(lines)


def _normalise_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for m in messages or []:
        role = m.get("role") or "user"
        content = m.get("content")
        if content is None:
            content = ""
        if not isinstance(content, str):
            content = json.dumps(content, ensure_ascii=False)

        if role == "tool":
            name = m.get("name") or "tool"
            content = f"[KẾT QUẢ CÔNG CỤ: {name}]\n{content}"
            role = "user"

        if role not in ("system", "user", "assistant"):
            role = "user"

        if out and out[-1]["role"] == role and role != "system":
            out[-1]["content"] = f"{out[-1]['content']}\n\n{content}"
            continue
        out.append({"role": role, "content": content})
    return out


def _fit_messages(
    messages: list[dict[str, Any]], max_context: int, reserve: int = 700
) -> list[dict[str, Any]]:
    from crazytop_ai import context as ctx  # noqa: PLC0415

    budget = max(512, max_context - reserve)
    head: list[dict[str, Any]] = []
    body = list(messages or [])
    if body and body[0].get("role") == "system":
        head = [body.pop(0)]

    used = ctx.messages_tokens(head)
    keep: list[dict[str, Any]] = []
    for m in reversed(body):
        cost = ctx.estimate_tokens(m.get("content") or "") + 4
        if keep and used + cost > budget:
            break
        keep.append(m)
        used += cost
    keep.reverse()

    while keep and keep[0].get("role") == "tool":
        keep.pop(0)
    return head + keep


class BrainUnavailable(RuntimeError):
    """Không có provider nào dùng được (cả cloud lẫn local)."""


class Brain:
    def __init__(self) -> None:
        self._router = None
        self._init_error: str | None = None
        self._local_url = os.getenv("OLLAMA_URL", "http://127.0.0.1:11434")
        self._local_model = os.getenv("MODEL_SMALL", DEFAULT_LOCAL_MODEL)
        self._local_only = os.getenv("BRAIN_LOCAL_ONLY", "0") in {"1", "true", "yes"}
        self._local_timeout = float(os.getenv("BRAIN_LOCAL_TIMEOUT", "300"))
        self._last_provider: str = "local"
        self._hedge_mode = (os.getenv("AI_HEDGE_MODE", "auto") or "auto").strip().lower()
        self._hedge_delay = float(os.getenv("AI_HEDGE_DELAY", "1.2"))
        self._hedge_candidates = max(1, int(os.getenv("AI_HEDGE_CANDIDATES", "2")))

    @property
    def provider(self) -> str:
        return self._last_provider

    @property
    def router(self):
        if self._router is not None or self._init_error is not None:
            return self._router
        if self._local_only:
            self._init_error = "BRAIN_LOCAL_ONLY=1"
            return None
        try:
            from crazytop_ai.config import load_env  # noqa: PLC0415
            from crazytop_ai.router import Router  # noqa: PLC0415

            load_env()
            self._router = Router()
            log.info("Brain: cloud router sẵn sàng, chuỗi = %s", self._router._rank())
        except Exception as exc:  # noqa: BLE001
            self._init_error = f"{type(exc).__name__}: {exc}"
            log.warning("Brain: không dựng được router (%s) — chỉ dùng local", self._init_error)
        return self._router

    def status(self) -> dict[str, Any]:
        info: dict[str, Any] = {
            "local_only": self._local_only,
            "local_url": self._local_url,
            "init_error": self._init_error,
            "last_provider": self._last_provider,
        }
        r = self.router
        if r is None:
            info["cloud"] = False
            info["chain"] = []
            return info
        try:
            info["cloud"] = True
            info["chain"] = r._rank()
            info["providers"] = r.status().get("providers", [])
        except Exception as exc:  # noqa: BLE001
            info["cloud"] = False
            info["error"] = str(exc)
        return info

    async def _cloud_chat(
        self,
        messages: list[dict[str, Any]],
        *,
        on_token: Callable[[str], Any] | None = None,
    ):
        from crazytop_ai import context as ctx  # noqa: PLC0415
        from crazytop_ai.types import Attempt, ChatResult, ProviderError  # noqa: PLC0415

        r = self.router
        if r is None:
            raise BrainUnavailable(self._init_error or "router chưa sẵn sàng")

        chain = r._rank()
        if not chain:
            raise BrainUnavailable("không provider cloud nào sẵn sàng")

        attempts: list[Attempt] = []
        last: Exception | None = None

        for name in chain:
            prov = r._providers.get(name)
            if prov is None:
                continue
            cfg = r.cfg.providers[name]
            msgs = _fit_messages(messages, cfg.max_context)

            for try_idx in range(r.cfg.max_retries_per_provider + 1):
                attempt = Attempt(provider=name, model=cfg.model)
                t0 = time.perf_counter()
                try:
                    text, usage, ttft = await prov.chat(
                        msgs,
                        temperature=min(r.cfg.temperature, 0.4),
                        max_tokens=r.cfg.max_tokens,
                        on_token=on_token,
                    )
                    text = trim_self_chat(text)
                    total_ms = (time.perf_counter() - t0) * 1000
                    if not usage.tokens_in:
                        usage.tokens_in = ctx.messages_tokens(msgs)
                    if not usage.tokens_out:
                        usage.tokens_out = ctx.estimate_tokens(text)

                    attempt.ok, attempt.ttft_ms, attempt.total_ms = True, ttft, total_ms
                    attempts.append(attempt)
                    r.store.record_success(name, total_ms, ttft)
                    r.store.log_tokens(name, usage.tokens_in, usage.tokens_out, total_ms)
                    self._last_provider = name
                    return ChatResult(
                        text=text,
                        provider=name,
                        model=cfg.model,
                        usage=usage,
                        ttft_ms=ttft,
                        total_ms=total_ms,
                        attempts=attempts,
                    )
                except ProviderError as exc:
                    last = exc
                    attempt.error, attempt.status = str(exc), exc.status
                    attempts.append(attempt)
                    if exc.retryable and try_idx < r.cfg.max_retries_per_provider:
                        await asyncio.sleep(r.cfg.retry_backoff * (try_idx + 1))
                        continue
                    cooldown = (
                        exc.retry_after
                        if exc.retry_after
                        else (
                            r.cfg.cooldown_quota
                            if (exc.quota or exc.status == 429)
                            else r.cfg.cooldown_error
                        )
                    )
                    r.store.record_failure(name, str(exc), cooldown)
                    break
                except Exception as exc:  # noqa: BLE001
                    last = exc
                    attempt.error = f"unexpected: {exc}"
                    attempts.append(attempt)
                    r.store.record_failure(name, attempt.error, r.cfg.cooldown_error)
                    break

        raise BrainUnavailable(f"tất cả provider lỗi: {last}")

    async def _local_chat(self, messages: list[dict[str, Any]], model: str, tools: list | None):
        import httpx  # noqa: PLC0415

        payload: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "stream": False,
            "keep_alive": os.getenv("OLLAMA_KEEP_ALIVE", "30m"),
            "options": {
                "num_ctx": int(os.getenv("OLLAMA_NUM_CTX", "4096")),
                "temperature": float(os.getenv("OLLAMA_TEMPERATURE", "0.3")),
                "stop": DEFAULT_STOP_SEQUENCES,
            },
        }
        if tools:
            payload["tools"] = tools
        async with httpx.AsyncClient(timeout=self._local_timeout) as c:
            r = await c.post(f"{self._local_url}/api/chat", json=payload)
            r.raise_for_status()
            self._last_provider = "local"
            msg = r.json()["message"]
            if isinstance(msg.get("content"), str):
                msg["content"] = trim_self_chat(msg["content"])
            return msg

    async def _local_stream(self, messages: list[dict[str, Any]], model: str, tools: list | None):
        import httpx  # noqa: PLC0415

        payload: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "stream": True,
            "keep_alive": os.getenv("OLLAMA_KEEP_ALIVE", "30m"),
            "options": {
                "num_ctx": int(os.getenv("OLLAMA_NUM_CTX", "4096")),
                "temperature": float(os.getenv("OLLAMA_TEMPERATURE", "0.3")),
                "stop": DEFAULT_STOP_SEQUENCES,
            },
        }
        if tools:
            payload["tools"] = tools
        timeout = httpx.Timeout(self._local_timeout, connect=min(15.0, self._local_timeout))
        async with httpx.AsyncClient(timeout=timeout) as c:
            async with c.stream("POST", f"{self._local_url}/api/chat", json=payload) as r:
                if r.status_code != 200:
                    await r.aread()
                    raise RuntimeError(f"ollama {r.status_code}")
                async for line in r.aiter_lines():
                    line = (line or "").strip()
                    if not line:
                        continue
                    try:
                        yield json.loads(line)
                    except json.JSONDecodeError:
                        continue

    async def complete(
        self,
        messages: list[dict[str, Any]],
        *,
        model_hint: str | None = None,
        tool_specs: list[dict[str, Any]] | None = None,
        allow_cloud: bool = True,
    ) -> dict[str, Any]:
        use_cloud = allow_cloud and not self._local_only and self.router is not None

        if use_cloud:
            protocol = build_tool_protocol(tool_specs)
            msgs = list(messages)
            if protocol:
                if msgs and msgs[0].get("role") == "system":
                    msgs[0] = {**msgs[0], "content": msgs[0]["content"] + protocol}
                else:
                    msgs.insert(0, {"role": "system", "content": protocol.strip()})
            msgs = _normalise_messages(msgs)
            try:
                res = await self._cloud_chat(msgs)
                clean, calls = extract_tool_calls(trim_self_chat(res.text))
                out: dict[str, Any] = {"role": "assistant", "content": clean}
                if calls:
                    out["tool_calls"] = calls
                return out
            except BrainUnavailable as exc:
                log.warning("Brain: cloud hỏng (%s) → chuyển local", exc)
            except Exception as exc:  # noqa: BLE001
                log.warning("Brain: cloud lỗi lạ (%s) → chuyển local", exc)

        model = model_hint or self._local_model
        try:
            return await self._local_chat(messages, model, tool_specs)
        except Exception as exc:  # noqa: BLE001
            raise BrainUnavailable(
                f"không đường nào trả lời được — cloud: {self._init_error or 'không provider sẵn sàng'}; "
                f"local ollama {self._local_url}: {type(exc).__name__}: {exc}"
            ) from exc

    def _use_hedge(self, chat_type: str | None) -> bool:
        mode = self._hedge_mode
        if mode in {"1", "on", "true", "always", "yes"}:
            return True
        if mode in {"0", "off", "false", "never", "no"}:
            return False
        return (chat_type or "private").strip().lower() in {"private", "dm", "user"}

    async def _hedge_runner(self, messages: list[dict[str, Any]], q: asyncio.Queue) -> None:
        from crazytop_ai import context as ctx  # noqa: PLC0415
        from crazytop_ai.types import Attempt, ChatResult  # noqa: PLC0415

        r = self.router
        if r is None:
            await q.put(("err", BrainUnavailable(self._init_error or "router chưa sẵn sàng")))
            await q.put(("end", None))
            return

        chain = r._rank()[: self._hedge_candidates]
        if not chain:
            await q.put(("err", BrainUnavailable("không provider cloud nào sẵn sàng")))
            await q.put(("end", None))
            return

        events: asyncio.Queue = asyncio.Queue()
        tasks: dict[str, asyncio.Task] = {}
        pending = list(chain)

        async def _attempt(name: str) -> None:
            prov = r._providers.get(name)
            cfg = r.cfg.providers[name]
            if prov is None:
                events.put_nowait(("err", name, BrainUnavailable(f"{name}: không có trong router")))
                return
            msgs = _fit_messages(messages, cfg.max_context)
            t0 = time.perf_counter()

            def _on_tok(tok: str) -> None:
                events.put_nowait(("tok", name, tok))

            try:
                text, usage, ttft = await prov.chat(
                    msgs,
                    temperature=min(r.cfg.temperature, 0.4),
                    max_tokens=r.cfg.max_tokens,
                    on_token=_on_tok,
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                events.put_nowait(("err", name, exc))
                return

            text = trim_self_chat(text)
            total_ms = (time.perf_counter() - t0) * 1000
            if not usage.tokens_in:
                usage.tokens_in = ctx.messages_tokens(msgs)
            if not usage.tokens_out:
                usage.tokens_out = ctx.estimate_tokens(text)
            events.put_nowait(
                (
                    "done",
                    name,
                    ChatResult(
                        text=text,
                        provider=name,
                        model=cfg.model,
                        usage=usage,
                        ttft_ms=ttft,
                        total_ms=total_ms,
                        attempts=[
                            Attempt(
                                provider=name,
                                model=cfg.model,
                                ok=True,
                                ttft_ms=ttft,
                                total_ms=total_ms,
                            )
                        ],
                    ),
                )
            )

        def _start_next() -> str | None:
            while pending:
                name = pending.pop(0)
                if name in tasks:
                    continue
                tasks[name] = asyncio.create_task(_attempt(name))
                return name
            return None

        loop = asyncio.get_running_loop()
        winner: str | None = None
        last_exc: Exception | None = None

        try:
            _start_next()
            deadline = loop.time() + max(0.0, self._hedge_delay)

            while True:
                if winner is None and pending and loop.time() >= deadline:
                    _start_next()

                timeout = None if (winner or not pending) else max(0.0, deadline - loop.time())
                try:
                    kind, name, payload = await asyncio.wait_for(events.get(), timeout=timeout)
                except asyncio.TimeoutError:
                    continue

                if winner is not None and name != winner:
                    continue

                if kind == "tok":
                    winner = winner or name
                    await q.put(("tok", payload))
                    continue

                if kind == "done":
                    winner = winner or name
                    r.store.record_success(name, payload.total_ms or 0.0, payload.ttft_ms)
                    r.store.log_tokens(
                        name,
                        payload.usage.tokens_in,
                        payload.usage.tokens_out,
                        payload.total_ms or 0.0,
                    )
                    self._last_provider = name
                    await q.put(("done", payload))
                    return

                last_exc = payload
                cooldown = getattr(payload, "retry_after", None) or (
                    r.cfg.cooldown_quota
                    if getattr(payload, "status", None) == 429
                    else r.cfg.cooldown_error
                )
                r.store.record_failure(name, str(payload), cooldown)

                if winner is not None:
                    await q.put(("err", payload))
                    return

                if _start_next() is None:
                    await q.put(("err", BrainUnavailable(f"tất cả provider lỗi: {last_exc}")))
                    return
                deadline = loop.time() + max(0.0, self._hedge_delay)
        finally:
            for t in tasks.values():
                if not t.done():
                    t.cancel()
            if tasks:
                await asyncio.gather(*tasks.values(), return_exceptions=True)
            await q.put(("end", None))

    async def stream(
        self,
        messages: list[dict[str, Any]],
        *,
        model_hint: str | None = None,
        tool_specs: list[dict[str, Any]] | None = None,
        allow_cloud: bool = True,
        chat_type: str = "private",
    ) -> AsyncIterator[dict[str, Any]]:
        use_cloud = allow_cloud and not self._local_only and self.router is not None

        if use_cloud:
            protocol = build_tool_protocol(tool_specs)
            msgs = list(messages)
            if protocol:
                if msgs and msgs[0].get("role") == "system":
                    msgs[0] = {**msgs[0], "content": msgs[0]["content"] + protocol}
                else:
                    msgs.insert(0, {"role": "system", "content": protocol.strip()})
            msgs = _normalise_messages(msgs)

            q: asyncio.Queue = asyncio.Queue()
            flt = ToolStreamFilter()

            async def _push(tok: str) -> None:
                await q.put(("tok", tok))

            async def _run() -> None:
                try:
                    res = await self._cloud_chat(msgs, on_token=_push)
                    await q.put(("done", res))
                except Exception as exc:  # noqa: BLE001
                    await q.put(("err", exc))
                finally:
                    await q.put(("end", None))

            if self._use_hedge(chat_type):
                task = asyncio.create_task(self._hedge_runner(msgs, q))
            else:
                task = asyncio.create_task(_run())
            started = False
            try:
                while True:
                    kind, payload = await q.get()
                    if kind == "end":
                        break
                    if kind == "tok":
                        piece = flt.feed(payload)
                        if piece:
                            started = True
                            yield {"message": {"content": piece}, "done": False}
                    elif kind == "done":
                        started = True
                        tail = flt.flush()
                        if tail:
                            yield {"message": {"content": tail}, "done": False}
                        _clean, calls = extract_tool_calls(trim_self_chat(payload.text))
                        msg: dict[str, Any] = {"role": "assistant", "content": ""}
                        if calls:
                            msg["tool_calls"] = calls
                        yield {"message": msg, "done": True}
                    elif kind == "err":
                        log.warning("Brain: cloud stream hỏng (%s)", payload)
                        if started:
                            yield {"message": {"content": ""}, "done": True}
                        else:
                            async with aclosing(
                                self._local_stream(
                                    messages, model_hint or self._local_model, tool_specs
                                )
                            ) as agen:
                                async for chunk in agen:
                                    yield chunk
                        break
            finally:
                task.cancel()
            return

        try:
            async with aclosing(
                self._local_stream(messages, model_hint or self._local_model, tool_specs)
            ) as agen:
                async for chunk in agen:
                    yield chunk
        except Exception as exc:  # noqa: BLE001
            raise BrainUnavailable(
                f"không đường nào trả lời được — cloud: {self._init_error or 'không provider sẵn sàng'}; "
                f"local ollama {self._local_url}: {type(exc).__name__}: {exc}"
            ) from exc

    async def aclose(self) -> None:
        if self._router is not None:
            try:
                await self._router.aclose()
            except Exception:  # noqa: BLE001
                pass


brain = Brain()