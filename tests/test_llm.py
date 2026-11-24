import asyncio

import pytest

from scout.config import ScoutSettings
from scout.llm import (
    FakeProvider,
    InvalidRequestError,
    ProviderConfigurationError,
    RateLimitError,
    build_provider,
    generate_with_resilience,
)


# El fake guionado devuelve las respuestas en orden y repite la última:
# así los tests reciben JSON válido sin red ni costo.
def test_fake_provider_guionado():
    provider = FakeProvider(responses=['{"a": 1}', lambda prompt: prompt.upper()])

    assert provider.generate("hola").text == '{"a": 1}'
    assert provider.generate("hola").text == "HOLA"
    assert provider.generate("chau").text == "CHAU"
    assert len(provider.calls) == 3


# Un prompt vacío es input inválido: se rechaza antes de llamar al modelo.
def test_prompt_vacio_es_invalido():
    with pytest.raises(InvalidRequestError):
        FakeProvider().generate("   ")


# Solo los errores transitorios se reintentan, con backoff (C3 p17).
def test_reintenta_solo_errores_transitorios():
    provider = FakeProvider(responses=["ok"], failures=["rate_limit", "transient"])

    outcome = asyncio.run(
        generate_with_resilience(provider, "hola", max_retries=2, base_delay_seconds=0)
    )

    assert outcome.result.text == "ok"
    assert outcome.attempts == 3
    assert [retry.error_type for retry in outcome.retries] == ["RateLimitError", "TransientProviderError"]


# Agotados los reintentos se propaga el último error transitorio.
def test_agota_reintentos():
    provider = FakeProvider(failures=["rate_limit", "rate_limit"])
    with pytest.raises(RateLimitError):
        asyncio.run(generate_with_resilience(provider, "hola", max_retries=1, base_delay_seconds=0))


# Un error de configuración no se reintenta: no cambiaría al repetir.
def test_error_de_configuracion_no_se_reintenta():
    provider = FakeProvider(failures=["config"])
    with pytest.raises(ProviderConfigurationError):
        asyncio.run(generate_with_resilience(provider, "hola", max_retries=3, base_delay_seconds=0))


# Modo seguro: sin USE_REAL_GEMINI se usa el fake.
def test_build_provider_modo_seguro(monkeypatch):
    monkeypatch.delenv("USE_REAL_GEMINI", raising=False)
    assert isinstance(build_provider(ScoutSettings()), FakeProvider)


# Cada asyncio.run tiene su event loop: el provider no reusa un cliente async de un loop
# cerrado (bug real: "Event loop is closed" al generar el CV después de evaluar).
def test_gemini_un_cliente_async_por_event_loop(monkeypatch):
    import asyncio
    from types import SimpleNamespace

    import google.genai

    from scout.llm.providers import GeminiProvider

    creados = []

    class ClienteFalso:
        def __init__(self, api_key, http_options=None):
            async def generate_content(**_):
                return SimpleNamespace(text="ok", usage_metadata=None)
            self.models = SimpleNamespace(generate_content=lambda **_: None)
            self.aio = SimpleNamespace(models=SimpleNamespace(generate_content=generate_content))
            creados.append(self)

    monkeypatch.setattr(google.genai, "Client", ClienteFalso)
    provider = GeminiProvider("clave-falsa", "modelo")
    assert asyncio.run(provider.agenerate("hola")).text == "ok"
    assert asyncio.run(provider.agenerate("hola")).text == "ok"
    assert len(creados) == 3  # el cliente sync + uno async por cada loop
