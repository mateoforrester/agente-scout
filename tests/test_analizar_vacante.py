import json

import httpx

from scout.llm import FakeProvider
from scout.sources import FixtureSource
from scout.sources.detalle import FixtureDetalleFetcher, HttpDetalleFetcher
from scout.tools import ExecutionContext, ToolCall, ToolPolicy, ToolRegistry
from scout.tools.analizar_vacante import crear_analizar_vacante
from scout.vacancy_repo import VacancyRepo


def _respuesta(**campos) -> str:
    return json.dumps(campos)


SUELDO_CON_CITA = _respuesta(
    sueldo_min=4000, sueldo_max=5200, moneda="USD", periodo_sueldo="monthly",
    evidencia_sueldo="USD 4,000 - 5,200 per month",
    paises_elegibles=["Remote"], evidencia_paises="we hire anywhere in the world",
)


def _preparar(tmp_path, respuesta, *, fetcher=None):
    repo = VacancyRepo(tmp_path / "vacancies.sqlite")
    repo.guardar_vacantes(FixtureSource().buscar("", max_resultados=50).vacantes)
    registry = ToolRegistry()
    registry.register(crear_analizar_vacante(
        user_id="user-1",
        repo=repo,
        provider=FakeProvider(responses=[respuesta]),
        fetcher=fetcher or FixtureDetalleFetcher(),
        retry_base_delay_seconds=0,
    ))
    return repo, registry


def _analizar(registry, vacante_id, datos, run_id="run-1"):
    return registry.run(
        ToolCall(tool_name="analizar_vacante_profundo", arguments={"vacante_id": vacante_id, "datos_buscados": datos}),
        context=ExecutionContext(user_id="user-1", run_id=run_id),
        policy=ToolPolicy(),
    )


# Encuentra el sueldo con cita verificable, lo guarda y marca el campo como inferido.
def test_completa_dato_con_cita(tmp_path):
    repo, registry = _preparar(tmp_path, SUELDO_CON_CITA)

    resultado = _analizar(registry, "fixture:002", ["sueldo"])

    vacante = repo.obtener_vacante("fixture:002")
    assert resultado.ok and resultado.metadata["encontrados"] == ["sueldo"]
    assert (vacante.sueldo_min, vacante.sueldo_max, vacante.moneda) == (4000, 5200, "USD")
    assert vacante.campos_inferidos == ["sueldo"]
    assert "Volvé a evaluar" in resultado.content


# Si el modelo "cita" algo que no está en la página, el dato se descarta: no se inventa.
def test_cita_inventada_se_descarta(tmp_path):
    inventado = _respuesta(sueldo_min=9000, sueldo_max=9000, moneda="USD", evidencia_sueldo="Salary: USD 9,000")
    repo, registry = _preparar(tmp_path, inventado)

    resultado = _analizar(registry, "fixture:002", ["sueldo"])

    assert resultado.metadata["descartados_por_cita"] == ["sueldo"]
    assert repo.obtener_vacante("fixture:002").sueldo_min is None


# Si la página no tiene el dato, se dice claramente (partial), sin rellenar.
def test_dato_que_no_aparece(tmp_path):
    repo, registry = _preparar(tmp_path, _respuesta())
    resultado = _analizar(registry, "fixture:009", ["sueldo", "modalidad"])
    assert resultado.ok and resultado.metadata["status"] == "partial"
    assert resultado.metadata["no_encontrados"] == ["sueldo", "modalidad"]
    # Le dice al agente qué significa, para que no la vuelva a analizar (prueba real del 21/11).
    assert "La página tampoco publica: sueldo, modalidad" in resultado.content
    assert "no vuelvas a analizar fixture:009" in resultado.content


# Revalidar antes de actuar: una vacante que ya no existe queda marcada como cerrada.
def test_vacante_cerrada(tmp_path):
    repo, registry = _preparar(tmp_path, _respuesta())
    resultado = _analizar(registry, "fixture:003", ["sueldo"])
    assert not resultado.ok and resultado.metadata["error_code"] == "vacante_cerrada"
    assert repo.obtener_vacante("fixture:003").cerrada


# El lector HTTP traduce 410 a "vacante cerrada" y una caída a error con código.
def test_fetcher_http():
    def handler(request):
        if "cerrada" in str(request.url):
            return httpx.Response(410)
        if "caida" in str(request.url):
            raise httpx.ConnectError("sin red", request=request)
        return httpx.Response(200, text="<p>Salary <b>USD 3000</b></p>")

    fetcher = HttpDetalleFetcher(httpx.Client(transport=httpx.MockTransport(handler)))
    assert fetcher.leer("x", "https://e.com/ok").texto == "Salary USD 3000"
    assert fetcher.leer("x", "https://e.com/cerrada").error_code == "vacante_cerrada"
    assert fetcher.leer("x", "https://e.com/caida").error_code == "unavailable"
    assert fetcher.leer("x", None).error_code == "sin_url"


# Himalayas bloquea la lectura automática de sus páginas: no se intenta (ni se gasta el
# presupuesto de análisis) y el agente recibe el motivo.
def test_fuente_sin_detalle(tmp_path):
    from scout.tools import ExecutionContext, ToolCall, ToolPolicy, ToolRegistry
    from scout.tools.analizar_vacante import crear_analizar_vacante
    from scout.llm import FakeProvider
    from scout.sources import FixtureSource
    from scout.sources.detalle import FixtureDetalleFetcher
    from scout.vacancy_repo import VacancyRepo

    repo = VacancyRepo(tmp_path / "vacancies.sqlite")
    vacante = FixtureSource().buscar("", max_resultados=1).vacantes[0].model_copy(
        update={"id": "himalayas:abc", "fuente": "himalayas", "dedup_key": "himalayas-abc"})
    repo.guardar_vacantes([vacante])
    registry = ToolRegistry()
    registry.register(crear_analizar_vacante(user_id="user-1", repo=repo, provider=FakeProvider(),
                                             fetcher=FixtureDetalleFetcher()))
    resultado = registry.run(
        ToolCall(tool_name="analizar_vacante_profundo", arguments={"vacante_id": "himalayas:abc", "datos_buscados": ["sueldo"]}),
        context=ExecutionContext(user_id="user-1", run_id="run-1"), policy=ToolPolicy())
    assert not resultado.ok and "no se puede leer" in resultado.content
