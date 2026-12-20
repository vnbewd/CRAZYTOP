"""CrazyTop AI Router — một lớp gọi AI xoay quanh nhiều nhà cung cấp.

Dùng:
    from crazytop_ai import Router
    r = Router()
    res = await r.chat("user:123", "xin chào")
    print(res.text, res.provider, res.total_ms)
"""
from .config import ProviderConfig, RouterConfig, load_env
from .router import Router
from .store import Store
from .types import Attempt, ChatResult, ProviderError, Usage

__version__ = "1.0.0"

__all__ = [
    "Router",
    "RouterConfig",
    "ProviderConfig",
    "Store",
    "ChatResult",
    "ProviderError",
    "Attempt",
    "Usage",
    "load_env",
    "__version__",
]
