"""Generación con salida estructurada validada y reparación acotada.

Basado en el patrón `classify_with_retry` de la Clase 2 (`reliability.py`):
1. Se pide JSON con la forma de un modelo Pydantic (structured output nativo, C2 p15).
2. La respuesta se valida con `model_validate_json`.
3. Si no valida, se reintenta **una vez** pidiendo corregir solo esos errores (C2 p25-26).
4. Si sigue inválida, se informa como error: nunca se inventa un resultado.

Los errores transitorios del proveedor los reintenta `generate_with_resilience`; la
reparación acá es por forma inválida. Son dos problemas distintos y cada uno se reintenta
en una sola capa (C12 p18).
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import re
from typing import Generic, TypeVar

from pydantic import BaseModel, ValidationError

from .errors import InvalidProviderResponseError
from .providers import GenerationResult, LLMProvider
from .resilience import generate_with_resilience

T = TypeVar("T", bound=BaseModel)

_BLOQUE_JSON = re.compile(r"\{.*\}", re.DOTALL)


class StructuredOutputError(InvalidProviderResponseError):
    """El modelo no devolvió una salida válida ni después de la reparación."""


@dataclass(frozen=True)
class StructuredResult(Generic[T]):
    """Salida validada más las generaciones que costó obtenerla (para tokenomics)."""

    value: T
    generations: tuple[GenerationResult, ...]
    repaired: bool

    @property
    def input_tokens(self) -> int:
        return sum(g.input_tokens for g in self.generations)

    @property
    def output_tokens(self) -> int:
        return sum(g.output_tokens for g in self.generations)


def schema_para_prompt(schema: type[BaseModel]) -> str:
    """JSON Schema compacto del modelo, para incluirlo en el prompt."""
    return json.dumps(schema.model_json_schema(), ensure_ascii=False)


def _extraer_json(texto: str) -> str:
    """Tolera que el modelo envuelva el JSON en texto o en un bloque de código."""
    match = _BLOQUE_JSON.search(texto)
    return match.group(0) if match else texto


async def generate_structured(
    provider: LLMProvider,
    prompt: str,
    schema: type[T],
    *,
    system: str | None = None,
    temperature: float = 0.1,
    timeout_seconds: float = 20.0,
    max_retries: int = 2,
    base_delay_seconds: float = 0.25,
    max_repairs: int = 1,
) -> StructuredResult[T]:
    """Genera y valida una salida con la forma de `schema`.

    Args:
        provider: Implementación de `LLMProvider`.
        prompt: Pedido completo (incluye el contexto ya armado).
        schema: Modelo Pydantic esperado.
        system: Instrucción de sistema.
        temperature: Baja por defecto: se busca consistencia, no creatividad.
        timeout_seconds: Timeout por intento.
        max_retries: Reintentos ante errores transitorios del proveedor.
        base_delay_seconds: Espera base del backoff.
        max_repairs: Reintentos por forma inválida.

    Returns:
        `StructuredResult` con el valor validado.

    Raises:
        StructuredOutputError: Si la salida no valida después de las reparaciones.
        LLMError: Errores del proveedor que no se resolvieron con reintentos.
    """
    generations: list[GenerationResult] = []
    pedido = prompt
    ultimo_error = ""

    for intento in range(max_repairs + 1):
        outcome = await generate_with_resilience(
            provider,
            pedido,
            system=system,
            temperature=temperature,
            response_schema=schema,
            timeout_seconds=timeout_seconds,
            max_retries=max_retries,
            base_delay_seconds=base_delay_seconds,
        )
        generations.append(outcome.result)
        try:
            value = schema.model_validate_json(_extraer_json(outcome.result.text))
            return StructuredResult(value=value, generations=tuple(generations), repaired=intento > 0)
        except ValidationError as exc:
            ultimo_error = "; ".join(
                f"{'.'.join(str(p) for p in error['loc']) or 'raíz'}: {error['msg']}"
                for error in exc.errors(include_url=False)
            )[:800]
            pedido = (
                f"{prompt}\n\nTu respuesta anterior no respetó el schema. "
                f"Corregí únicamente estos errores y devolvé SOLO el JSON: {ultimo_error}"
            )

    raise StructuredOutputError(f"Salida inválida luego de reparar: {ultimo_error}")
