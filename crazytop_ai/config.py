"""Cấu hình router.

Đọc từ .env (không cần thư viện ngoài) và/hoặc biến môi trường.
Mọi provider đều tắt/bật được riêng; provider không có API key thì tự động bỏ qua.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

# Thứ tự mặc định: free quota trước, rẻ sau, local cuối cùng.
# Vì sao Gemini đứng đầu (không phải Groq dù Groq nhanh hơn):
#   Ring 0 + skill + memory ≈ 3.500–5.000 token MỖI lượt. Groq free chỉ
#   ~12.000 TPM → 3 câu là 429. Gemini free 1M TPM / 15 RPM chịu được prompt
#   to. Xếp Groq đầu = chết ở câu thứ 3, không phải nhanh hơn.
DEFAULT_ORDER = ["gemini", "cerebras", "groq", "deepseek", "mistral", "ollama"]


# Tên biến đã đọc được từ file .env (dùng cho chế độ strict)
_ENV_FILE_KEYS: set[str] = set()


def load_env(path: str | Path = ".env", override: bool = False) -> None:
    """Đọc file .env đơn giản (KEY=VALUE, bỏ qua # và dòng trống)."""
    p = Path(path)
    if not p.exists():
        return
    for raw in p.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k, v = k.strip(), v.strip().strip('"').strip("'")
        if override or k not in os.environ:
            os.environ[k] = v
        _ENV_FILE_KEYS.add(k)


@dataclass
class ProviderConfig:
    name: str
    kind: str  # "openai" | "gemini" | "ollama"
    base_url: str
    model: str
    api_key_env: str = ""
    enabled: bool = True
    timeout: float = 60.0
    # giới hạn free tier mỗi ngày (số request). 0 = không giới hạn.
    daily_limit: int = 0
    # giá tham khảo USD / 1M token (in, out) để báo cáo chi phí; 0 = free
    price_in: float = 0.0
    price_out: float = 0.0
    max_context: int = 32000
    extra_headers: dict[str, str] = field(default_factory=dict)

    @property
    def env_strict(self) -> bool:
        return os.environ.get("CRAZYTOP_ENV_STRICT", "0") not in {"0", "false", ""}

    @property
    def api_key(self) -> str:
        if not self.api_key_env:
            return ""
        # Chế độ strict: chỉ nhận key khai báo trong .env của dự án.
        # Tránh việc router "mượn" key của công cụ khác đang có trong môi trường
        # (trên server hay xảy ra: DEEPSEEK_API_KEY của tool khác, key của CI…).
        if self.env_strict and self.api_key_env not in _ENV_FILE_KEYS:
            return ""
        return os.environ.get(self.api_key_env, "").strip()

    @property
    def key_source(self) -> str:
        if not self.api_key_env:
            return "none"
        if self.api_key_env in _ENV_FILE_KEYS:
            return ".env"
        if os.environ.get(self.api_key_env):
            return "none" if self.env_strict else "process-env"
        return "none"

    @property
    def ready(self) -> bool:
        if not self.enabled:
            return False
        if self.kind == "ollama":
            return True  # local, không cần key
        if not self.api_key_env:
            return True  # endpoint không cần auth (self-host, gateway nội bộ)
        return bool(self.api_key)


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


def default_providers() -> dict[str, ProviderConfig]:
    """Bảng provider mặc định.

    Đổi model ở đây (hoặc bằng biến môi trường <NAME>_MODEL) khi nhà cung cấp
    ra bản mới. Không cần sửa code router.
    """
    base = {
        # Groq: nhanh nhất trong nhóm free (300-500 tok/s). Model đổi thường xuyên,
        # nên để trong env GROQ_MODEL.
        "groq": ProviderConfig(
            name="groq",
            kind="openai",
            base_url="https://api.groq.com/openai/v1",
            model=os.environ.get("GROQ_MODEL", "llama-3.3-70b-versatile"),
            api_key_env="GROQ_API_KEY",
            daily_limit=_env_int("GROQ_DAILY_LIMIT", 1000),
            max_context=128000,
        ),
        # Cerebras: token/ngày lớn, cực nhanh.
        "cerebras": ProviderConfig(
            name="cerebras",
            kind="openai",
            base_url="https://api.cerebras.ai/v1",
            model=os.environ.get("CEREBRAS_MODEL", "llama-3.3-70b"),
            api_key_env="CEREBRAS_API_KEY",
            daily_limit=_env_int("CEREBRAS_DAILY_LIMIT", 1000),
            max_context=128000,
        ),
        # Gemini: free tier theo ngày, có key thật, đọc file dài tốt.
        # Dùng endpoint OpenAI-compatible của Google cho gọn (cùng một adapter).
        "gemini": ProviderConfig(
            name="gemini",
            kind="openai",
            base_url="https://generativelanguage.googleapis.com/v1beta/openai",
            model=os.environ.get("GEMINI_MODEL", "gemini-2.0-flash"),
            api_key_env="GEMINI_API_KEY",
            daily_limit=_env_int("GEMINI_DAILY_LIMIT", 200),
            max_context=1000000,
        ),
        "mistral": ProviderConfig(
            name="mistral",
            kind="openai",
            base_url="https://api.mistral.ai/v1",
            model=os.environ.get("MISTRAL_MODEL", "mistral-large-latest"),
            api_key_env="MISTRAL_API_KEY",
            daily_limit=_env_int("MISTRAL_DAILY_LIMIT", 500),
            max_context=128000,
        ),
        # DeepSeek: không free nhưng rẻ gần như free. Đặt sau các bậc free.
        "deepseek": ProviderConfig(
            name="deepseek",
            kind="openai",
            base_url="https://api.deepseek.com/v1",
            model=os.environ.get("DEEPSEEK_MODEL", "deepseek-chat"),
            api_key_env="DEEPSEEK_API_KEY",
            daily_limit=_env_int("DEEPSEEK_DAILY_LIMIT", 0),
            price_in=_env_float("DEEPSEEK_PRICE_IN", 0.27),
            price_out=_env_float("DEEPSEEK_PRICE_OUT", 1.10),
            max_context=64000,
        ),
        # Ollama local (Qwen) - đường cuối, 0 đồng, không bao giờ bị ban.
        "ollama": ProviderConfig(
            name="ollama",
            kind="ollama",
            base_url=os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434"),
            model=os.environ.get("OLLAMA_MODEL", "qwen2.5:3b"),
            daily_limit=0,
            max_context=8192,
            timeout=180.0,
        ),
    }
    # cho phép đổi model bằng env <NAME>_MODEL
    for key, p in base.items():
        env_model = os.environ.get(f"{key.upper()}_MODEL")
        if env_model:
            p.model = env_model
        if os.environ.get(f"{key.upper()}_DISABLED", "").lower() in {"1", "true", "yes"}:
            p.enabled = False
    return base


@dataclass
class RouterConfig:
    providers: dict[str, ProviderConfig] = field(default_factory=default_providers)
    order: list[str] = field(default_factory=lambda: list(DEFAULT_ORDER))
    db_path: str = os.environ.get("CRAZYTOP_DB", "crazytop_ai.db")
    # context
    max_history_messages: int = _env_int("AI_MAX_HISTORY", 24)
    reserve_tokens: int = _env_int("AI_RESERVE_TOKENS", 700)  # chừa chỗ cho câu trả lời
    # cooldown
    cooldown_quota: float = _env_float("AI_COOLDOWN_QUOTA", 900.0)  # 15 phút khi 429
    cooldown_error: float = _env_float("AI_COOLDOWN_ERROR", 120.0)
    max_retries_per_provider: int = _env_int("AI_RETRIES", 1)
    retry_backoff: float = _env_float("AI_RETRY_BACKOFF", 0.8)
    # ưu tiên theo tốc độ đo thật
    prefer_fastest: bool = os.environ.get("AI_PREFER_FASTEST", "1") not in {"0", "false"}
    temperature: float = _env_float("AI_TEMPERATURE", 0.6)
    max_tokens: int = _env_int("AI_MAX_TOKENS", 2048)
    # --- hedge: đua 2 nhà, nhà nào ra chữ đầu trước thì thắng ---
    # auto  = bật cho chat riêng, TẮT cho nhóm/kênh (nhóm nhiều lượt → tốn quota gấp đôi)
    # on/off= luôn bật / luôn tuần tự
    hedge_mode: str = (os.environ.get("AI_HEDGE_MODE", "auto") or "auto").strip().lower()
    # chờ chữ đầu bao lâu thì bắn thêm nhà thứ 2 (giây). 1,2s = mốc người dùng
    # bắt đầu thấy "chậm". Thấp hơn 0,8s thì gần như lúc nào cũng đua → tốn quota.
    hedge_delay: float = _env_float("AI_HEDGE_DELAY", 1.2)
    # đua tối đa bao nhiêu nhà (2 là đủ; 3 chỉ khi mạng rất tệ)
    hedge_candidates: int = _env_int("AI_HEDGE_CANDIDATES", 2)

    def ready_providers(self) -> list[str]:
        """Provider đang bật + có key, giữ nguyên thứ tự ưu tiên."""
        return [n for n in self.order if n in self.providers and self.providers[n].ready]
