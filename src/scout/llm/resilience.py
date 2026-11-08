"""Llamadas al LLM con timeout y reintentos acotados.

Basado en `resilience.py` de la Clase 3. Es la única capa que reintenta errores del
modelo: si cada capa reintentara, una falla se multiplicaría sin control (C12 p18,
"evitemos retries anidados").
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import random
from typing import Callable

from pydantic import BaseModel

from .errors import ProviderTimeoutError, RateLimitError, TransientProviderError
from .providers import GenerationResult, LLMProvider

RETRYABLE_ERRORS = (RateLimitError, ProviderTimeoutError, TransientProviderError)


@dataclass(frozen=True)
class RetryEvent:
    """Un reintento ocurrido, para trazas."""

    attempt: int
    error_type: str
    message: str
    next_delay_seconds: float


@dataclass(frozen=True)
class CallOutcome:
    """Resultado final más el historial de reintentos."""

    result: GenerationResult
    attempts: int
    retries: tuple[RetryEvent, ...]


async def generate_with_resilience(
    provider: LLMProvider,
    prompt: str,
    *,
    system: str | None = None,
    temperature: float = 0.2,
    response_schema: type[BaseModel] | None = None,
    timeout_seconds: float = 20.0,
    max_retries: int = 2,
    base_delay_seconds: float = 0.25,
    jitter: bool = False,
    on_retry: Callable[[RetryEvent], None] | None = None,
) -> CallOutcome:
    """Genera con timeout y backoff exponencial sobre errores transitorios.

    Args:
        provider: Implementación de `LLMProvider`.
        prompt: Texto a enviar.
        system: Instrucción de sistema.
        temperature: Temperatura de muestreo.
        response_schema: Modelo Pydantic para pedir JSON estructurado nativo.
        timeout_seconds: Tiempo máximo por intento.
        max_retries: Reintentos adicionales después del primer intento.
        base_delay_seconds: Espera base del backoff.
        jitter: Agrega variación aleatoria a la espera.
        on_retry: Callback para registrar cada reintento.

    Returns:
        `CallOutcome` con el resultado y los reintentos ocurridos.

    Raises:
        El último error transitorio si se agotan los reintentos; los errores no
        transitorios (configuración, input inválido) se propagan sin reintentar.
    """
    retries: list[RetryEvent] = []

    for attempt in range(1, max_retries + 2):
        try:
            result = await asyncio.wait_for(
                provider.agenerate(
                    prompt, system=system, temperature=temperature, response_schema=response_schema
                ),
                timeout=timeout_seconds,
            )
            return CallOutcome(result=result, attempts=attempt, retries=tuple(retries))
        except asyncio.TimeoutError:
            error: Exception = ProviderTimeoutError(f"La llamada superó {timeout_seconds:.2f} segundos")
        except RETRYABLE_ERRORS as exc:
            error = exc

        if attempt > max_retries:
            raise error

        delay = base_delay_seconds * (2 ** (attempt - 1))
        if jitter:
            delay *= random.uniform(0.8, 1.2)

        event = RetryEvent(
            attempt=attempt,
            error_type=type(error).__name__,
            message=str(error),
            next_delay_seconds=round(delay, 4),
        )
        retries.append(event)
        if on_retry:
            on_retry(event)
        await asyncio.sleep(delay)

    raise RuntimeError("Estado inalcanzable")
