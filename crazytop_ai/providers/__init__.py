"""Factory provider."""
from __future__ import annotations

from ..config import ProviderConfig
from .base import BaseProvider
from .gemini import GeminiProvider
from .ollama import OllamaProvider
from .openai_compat import OpenAICompatProvider

_KINDS = {
    "openai": OpenAICompatProvider,
    "gemini": GeminiProvider,
    "ollama": OllamaProvider,
}


def build(cfg: ProviderConfig) -> BaseProvider:
    cls = _KINDS.get(cfg.kind)
    if cls is None:
        raise ValueError(f"kind không hỗ trợ: {cfg.kind} (provider {cfg.name})")
    return cls(cfg)


__all__ = ["build", "BaseProvider", "OpenAICompatProvider", "GeminiProvider", "OllamaProvider"]
