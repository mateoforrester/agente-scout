"""Tests del `GeminiDecider` sin red: un cliente simulado reemplaza al SDK."""

from types import SimpleNamespace

import pytest

from scout.agent.deciders import GeminiDecider, VistaDecider
from scout.llm.errors import ProviderConfigurationError, RateLimitError

VISTA = VistaDecider(objetivo="buscame vacantes", contexto="## Pedido del usuario\nbuscame vacantes",
                     observaciones=[], declarations=[{"name": "buscar_vacantes", "description": "Busca.",
                                                      "parameters": {"type": "object", "properties": {}}}])


def _respuesta(*parts, entrada=100, salida=20):
    return SimpleNamespace(
        candidates=[SimpleNamespace(content=SimpleNamespace(parts=list(parts)))],
        usage_metadata=SimpleNamespace(prompt_token_count=entrada, candidates_token_count=salida),
    )


def _llamada(nombre, **args):
    return SimpleNamespace(function_call=SimpleNamespace(name=nombre, args=args), text=None)


def _texto(texto):
    return SimpleNamespace(function_call=None, text=texto)


def _decider(*respuestas):
    """GeminiDecider con un cliente falso que devuelve (o lanza) las respuestas en orden."""
    pendientes = list(respuestas)
    llamadas = []

    def generate_content(**kwargs):
        llamadas.append(kwargs)
        respuesta = pendientes.pop(0)
        if isinstance(respuesta, Exception):
            raise respuesta
        return respuesta

    decider = object.__new__(GeminiDecider)
    decider.client = SimpleNamespace(models=SimpleNamespace(generate_content=generate_content))
    decider.model, decider.max_retries, decider.base_delay_s = "modelo", 2, 0
    return decider, llamadas


def test_function_call():
    decider, llamadas = _decider(_respuesta(_llamada("buscar_vacantes", consulta="python")))
    resultado = decider.decide(VISTA)
    assert resultado.decision.action == "tool" and resultado.decision.tool_name == "buscar_vacantes"
    assert resultado.decision.arguments == {"consulta": "python"}
    assert (resultado.input_tokens, resultado.output_tokens) == (100, 20)
    # El SDK solo propone: el function calling automático está deshabilitado.
    assert llamadas[0]["config"].automatic_function_calling.disable is True


def test_texto_final():
    decider, _ = _decider(_respuesta(_texto("Encontré 3 vacantes.")))
    assert decider.decide(VISTA).decision.final_answer == "Encontré 3 vacantes."


# Varias tools en una respuesta: se ejecuta la primera (una por paso) y las demás quedan registradas.
def test_varias_function_calls():
    decider, _ = _decider(_respuesta(_llamada("buscar_vacantes"), _llamada("evaluar_fit"), _llamada("proponer_adaptar_cv")))
    resultado = decider.decide(VISTA)
    assert resultado.decision.tool_name == "buscar_vacantes"
    assert resultado.llamadas_ignoradas == ["evaluar_fit", "proponer_adaptar_cv"]


# Un error transitorio (429) se reintenta; uno de configuración (API key) no.
def test_reintenta_solo_errores_transitorios():
    decider, llamadas = _decider(Exception("429 resource exhausted"), _respuesta(_texto("Listo.")))
    assert decider.decide(VISTA).decision.final_answer == "Listo." and len(llamadas) == 2

    decider, llamadas = _decider(Exception("401 API key not valid"))
    with pytest.raises(ProviderConfigurationError):
        decider.decide(VISTA)
    assert len(llamadas) == 1

    decider, llamadas = _decider(*[Exception("429 rate limit")] * 3)
    with pytest.raises(RateLimitError):
        decider.decide(VISTA)
    assert len(llamadas) == 3  # 1 intento + 2 reintentos


# Toda llamada a Gemini tiene tiempo máximo: una conexión colgada no bloquea un pedido para siempre
# (sin timeout, un hilo puede quedar esperando en SSL_read indefinidamente).
def test_clientes_de_gemini_con_timeout():
    from scout.agent.deciders import GeminiDecider
    from scout.llm.providers import GeminiProvider

    decider = GeminiDecider("key-falsa", "modelo", http_timeout_s=45)
    assert decider.client._api_client._http_options.timeout == 45_000
    provider = GeminiProvider("key-falsa", "modelo", http_timeout_s=30)
    assert provider.client._api_client._http_options.timeout == 30_000


# Si Gemini se cuelga, Scout corta con su propio reloj (no depende del timeout del SDK, que puede no
# respetarse) y no reintenta: un cuelgue suele durar minutos. El usuario recibe un aviso claro.
def test_corta_si_gemini_no_responde():
    import time

    from scout.llm.errors import ProviderTimeoutError, mensaje_para_el_usuario

    decider, llamadas = _decider()

    def colgado(**kwargs):
        llamadas.append(kwargs)
        time.sleep(5)

    decider.client = SimpleNamespace(models=SimpleNamespace(generate_content=colgado))
    decider.plazo_s = 0.3
    inicio = time.perf_counter()
    with pytest.raises(ProviderTimeoutError) as error:
        decider.decide(VISTA)
    assert time.perf_counter() - inicio < 2 and len(llamadas) == 1
    assert "no respondió a tiempo" in mensaje_para_el_usuario(error.value)
