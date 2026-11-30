"""Providers de LLM detrás de un mismo contrato.

Particularidades:
- `FakeProvider` acepta respuestas guionadas: los tests y la demo offline necesitan
  devolver JSON válido de `EvaluacionFit` o `RevisionCV`, no texto genérico.
- Sin streaming: Scout no lo usa (el chat muestra respuestas completas).
"""

from __future__ import annotations

import asyncio
from dataclasses import asdict, dataclass
import time
from typing import Callable, Protocol

from pydantic import BaseModel

from .errors import (
    CuotaAgotadaError,
    InvalidProviderResponseError,
    InvalidRequestError,
    ProviderConfigurationError,
    ProviderTimeoutError,
    RateLimitError,
    TransientProviderError,
)


@dataclass(frozen=True)
class GenerationResult:
    """Resultado de dominio de una generación: texto + métricas para tokenomics."""

    text: str
    model: str
    provider: str
    latency_ms: float
    input_tokens: int
    output_tokens: int
    finish_reason: str = "stop"

    def to_dict(self) -> dict:
        """Serializa el resultado para trazas y reportes."""
        return asdict(self)


class LLMProvider(Protocol):
    """Contrato que usa todo Scout. Las implementaciones son intercambiables."""

    def generate(
        self,
        prompt: str,
        *,
        system: str | None = None,
        temperature: float = 0.2,
        response_schema: type[BaseModel] | None = None,
    ) -> GenerationResult:
        ...

    async def agenerate(
        self,
        prompt: str,
        *,
        system: str | None = None,
        temperature: float = 0.2,
        response_schema: type[BaseModel] | None = None,
    ) -> GenerationResult:
        ...


# Una respuesta guionada puede ser texto fijo o una función del prompt.
RespuestaGuionada = str | Callable[[str], str]


class FakeProvider:
    """Provider determinístico para testear y hacer demos sin red ni costo.

    Args:
        model: Nombre que aparece en trazas.
        responses: Respuestas guionadas, en orden. Cada una puede ser un texto o una
            función que recibe el prompt. Si se agotan, se repite la última.
        failures: Fallas a simular antes de responder (`rate_limit`, `transient`,
            `timeout`, `empty`, `config`), una por llamada.
        delay_seconds: Latencia simulada.
    """

    def __init__(
        self,
        model: str = "fake-llm",
        *,
        responses: list[RespuestaGuionada] | None = None,
        failures: list[str] | None = None,
        delay_seconds: float = 0.0,
    ):
        self.model = model
        self.responses = list(responses or [])
        self.failures = list(failures or [])
        self.delay_seconds = delay_seconds
        self.calls: list[str] = []

    def _validate(self, prompt: str) -> None:
        if not isinstance(prompt, str) or not prompt.strip():
            raise InvalidRequestError("El prompt no puede estar vacío")

    def _maybe_fail(self) -> None:
        if not self.failures:
            return
        failure = self.failures.pop(0)
        mapping = {
            "rate_limit": RateLimitError("429 simulado: demasiadas solicitudes"),
            "transient": TransientProviderError("503 simulado: proveedor no disponible"),
            "timeout": ProviderTimeoutError("timeout simulado por el provider"),
            "empty": InvalidProviderResponseError("respuesta simulada vacía"),
            "config": ProviderConfigurationError("credencial simulada inválida"),
        }
        raise mapping[failure]

    def _answer(self, prompt: str) -> str:
        if not self.responses:
            last_line = next(
                (line.strip() for line in reversed(prompt.splitlines()) if line.strip()),
                prompt.strip(),
            )
            return f"Respuesta simulada para: {last_line[:120]}"
        response = self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]
        return response(prompt) if callable(response) else response

    def _result(self, text: str, prompt: str, started: float) -> GenerationResult:
        return GenerationResult(
            text=text,
            model=self.model,
            provider="fake",
            latency_ms=round((time.perf_counter() - started) * 1000, 2),
            input_tokens=max(1, len(prompt.split())),
            output_tokens=max(1, len(text.split())),
        )

    def generate(
        self,
        prompt: str,
        *,
        system: str | None = None,
        temperature: float = 0.2,
        response_schema: type[BaseModel] | None = None,
    ) -> GenerationResult:
        self._validate(prompt)
        self.calls.append(prompt)
        started = time.perf_counter()
        time.sleep(self.delay_seconds)
        self._maybe_fail()
        return self._result(self._answer(prompt), prompt, started)

    async def agenerate(
        self,
        prompt: str,
        *,
        system: str | None = None,
        temperature: float = 0.2,
        response_schema: type[BaseModel] | None = None,
    ) -> GenerationResult:
        self._validate(prompt)
        self.calls.append(prompt)
        started = time.perf_counter()
        await asyncio.sleep(self.delay_seconds)
        self._maybe_fail()
        return self._result(self._answer(prompt), prompt, started)


def con_plazo(funcion, plazo_s: float):
    """Corre una llamada sincrónica a Gemini con un tiempo máximo que controla Scout.

    El timeout HTTP del SDK no siempre se respeta (se observaron llamadas colgadas de minutos), así
    que la llamada corre en un hilo aparte y, si no termina en `plazo_s`, se corta con
    `ProviderTimeoutError`. El hilo queda terminando en segundo plano; su resultado se descarta.
    """
    import threading

    resultado: dict = {}
    terminado = threading.Event()

    def correr() -> None:
        try:
            resultado["valor"] = funcion()
        except BaseException as exc:  # se relanza en el hilo que espera
            resultado["error"] = exc
        finally:
            terminado.set()

    threading.Thread(target=correr, daemon=True, name="llamada-gemini").start()
    if not terminado.wait(plazo_s):
        raise ProviderTimeoutError(f"Gemini no respondió en {plazo_s:.0f} segundos")
    if "error" in resultado:
        raise resultado["error"]
    return resultado["valor"]


def opciones_http(timeout_s: float):
    """Tiempo máximo por llamada HTTP a Gemini (el SDK lo recibe en milisegundos).

    Sin esto, una conexión que Gemini deja colgada bloquea para siempre: el límite de tiempo del
    pedido se revisa entre pasos, no durante una llamada. Toda llamada externa lleva timeout.
    """
    from google.genai import types

    return types.HttpOptions(timeout=int(timeout_s * 1000))


class GeminiProvider:
    """Adaptador del Google Gen AI SDK al contrato `LLMProvider`."""

    def __init__(self, api_key: str | None, model: str, *, http_timeout_s: float = 90.0):
        """Crea el cliente de Gemini.

        Raises:
            ProviderConfigurationError: Si falta la API key.
        """
        if not api_key:
            raise ProviderConfigurationError("Falta GEMINI_API_KEY")
        from google import genai

        self.model = model
        self._api_key = api_key
        self._http = opciones_http(http_timeout_s)
        self._plazo_s = http_timeout_s
        self.client = genai.Client(api_key=api_key, http_options=self._http)
        # El cliente async queda atado al event loop donde se usó por primera vez. Scout
        # corre cada lote con su propio `asyncio.run` (evaluar_fit, adaptar_cv…), así que se
        # crea uno por loop: reusar el de un loop ya cerrado falla con "Event loop is closed".
        self._aio_client = None
        self._aio_loop = None

    def _cliente_async(self):
        import asyncio

        from google import genai

        loop = asyncio.get_running_loop()
        if self._aio_client is None or self._aio_loop is not loop:
            self._aio_client = genai.Client(api_key=self._api_key, http_options=self._http).aio
            self._aio_loop = loop
        return self._aio_client

    async def aclose(self) -> None:
        """Cierra el cliente async dentro de su propio loop (antes de que `asyncio.run` lo cierre)."""
        if self._aio_client is not None:
            await self._aio_client.aclose()
            self._aio_client = self._aio_loop = None

    @staticmethod
    def _map_exception(exc: Exception) -> Exception:
        """Traduce errores del SDK a la jerarquía propia (qué se reintenta y qué no)."""
        text = str(exc).lower()
        if ("429" in text or "resource_exhausted" in text) and ("per day" in text or "perday" in text):
            return CuotaAgotadaError(str(exc))
        if "429" in text or "rate limit" in text or "resource exhausted" in text:
            return RateLimitError(str(exc))
        if "timeout" in text or "timed out" in text:
            return ProviderTimeoutError(str(exc))
        if "401" in text or "403" in text or "api key" in text:
            return ProviderConfigurationError(str(exc))
        return TransientProviderError(str(exc))

    @staticmethod
    def _config(system: str | None, temperature: float, response_schema: type[BaseModel] | None):
        """Arma la configuración que pide el SDK.

        Con `response_schema`, Gemini devuelve JSON con la forma del modelo Pydantic
        (structured output nativo). Igual se valida del lado de Scout: la forma
        válida no garantiza que el contenido sea correcto.
        """
        from google.genai import types

        extra = (
            {"response_mime_type": "application/json", "response_schema": response_schema}
            if response_schema is not None
            else {}
        )
        return types.GenerateContentConfig(system_instruction=system, temperature=temperature, **extra)

    @staticmethod
    def _usage(response) -> tuple[int, int]:
        """Lee los tokens consumidos (entrada, salida)."""
        usage = getattr(response, "usage_metadata", None)
        return (
            int(getattr(usage, "prompt_token_count", 0) or 0),
            int(getattr(usage, "candidates_token_count", 0) or 0),
        )

    def _normalize(self, response, started: float) -> GenerationResult:
        """Convierte la respuesta cruda del SDK en `GenerationResult`."""
        text = response.text or ""
        if not text.strip():
            raise InvalidProviderResponseError("Gemini devolvió texto vacío")
        input_tokens, output_tokens = self._usage(response)
        return GenerationResult(
            text=text,
            model=self.model,
            provider="gemini",
            latency_ms=round((time.perf_counter() - started) * 1000, 2),
            input_tokens=input_tokens,
            output_tokens=output_tokens,
        )

    def generate(
        self,
        prompt: str,
        *,
        system: str | None = None,
        temperature: float = 0.2,
        response_schema: type[BaseModel] | None = None,
    ) -> GenerationResult:
        if not prompt.strip():
            raise InvalidRequestError("El prompt no puede estar vacío")
        started = time.perf_counter()
        try:
            response = con_plazo(lambda: self.client.models.generate_content(
                model=self.model, contents=prompt, config=self._config(system, temperature, response_schema)
            ), self._plazo_s)
            return self._normalize(response, started)
        except (InvalidProviderResponseError, ProviderTimeoutError):
            raise
        except Exception as exc:
            raise self._map_exception(exc) from exc

    async def agenerate(
        self,
        prompt: str,
        *,
        system: str | None = None,
        temperature: float = 0.2,
        response_schema: type[BaseModel] | None = None,
    ) -> GenerationResult:
        if not prompt.strip():
            raise InvalidRequestError("El prompt no puede estar vacío")
        started = time.perf_counter()
        try:
            response = await self._cliente_async().models.generate_content(
                model=self.model, contents=prompt, config=self._config(system, temperature, response_schema)
            )
            return self._normalize(response, started)
        except InvalidProviderResponseError:
            raise
        except Exception as exc:
            raise self._map_exception(exc) from exc


def correr_async(coro, provider):
    """`asyncio.run` que además cierra el cliente async del provider al terminar.

    Cada tool corre su lote con su propio event loop; si el cliente no se cierra adentro del
    loop, al liberarse intenta cerrarse en un loop ya terminado ("Event loop is closed").
    """
    import asyncio

    async def _con_cierre():
        try:
            return await coro
        finally:
            cerrar = getattr(provider, "aclose", None)
            if cerrar is not None:
                await cerrar()

    return asyncio.run(_con_cierre())


def build_provider(settings, model: str | None = None) -> LLMProvider:
    """Elige el provider según la configuración: Gemini real solo si se habilitó.

    Args:
        settings: `ScoutSettings`.
        model: Modelo a usar; por defecto `settings.default_model` (routing).
    """
    model = model or settings.default_model
    if settings.use_real_gemini:
        return GeminiProvider(settings.api_key_value(), model, http_timeout_s=settings.gemini_http_timeout_seconds)
    return FakeProvider(model=f"fake:{model}")
