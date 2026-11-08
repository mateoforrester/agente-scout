"""Capa de modelos: contrato de provider, errores y reintentos.

Basada en `providers.py`, `errors.py` y `resilience.py` de la Clase 3 (Python profesional
para LLMs). El resto de Scout depende del contrato `LLMProvider`, nunca del SDK de Gemini
directamente: así los tests y la demo offline usan `FakeProvider` sin red ni costo.
"""

from .errors import (
    InvalidProviderResponseError,
    InvalidRequestError,
    LLMError,
    ProviderConfigurationError,
    ProviderTimeoutError,
    RateLimitError,
    TransientProviderError,
)
from .providers import FakeProvider, GeminiProvider, GenerationResult, LLMProvider, build_provider
from .resilience import CallOutcome, RetryEvent, generate_with_resilience

__all__ = [
    "CallOutcome",
    "FakeProvider",
    "GeminiProvider",
    "GenerationResult",
    "InvalidProviderResponseError",
    "InvalidRequestError",
    "LLMError",
    "LLMProvider",
    "ProviderConfigurationError",
    "ProviderTimeoutError",
    "RateLimitError",
    "RetryEvent",
    "TransientProviderError",
    "build_provider",
    "generate_with_resilience",
]
