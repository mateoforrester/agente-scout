import json
from pathlib import Path
import re

from scout.llm import FakeProvider
from scout.schemas import Perfil, Preferencias
from scout.skills_loader import SkillLoader
from scout.sources import FixtureSource
from scout.tools import ExecutionContext, ToolCall, ToolPolicy, ToolRegistry
from scout.tools.evaluar_fit import crear_evaluar_fit
from scout.vacancy_repo import VacancyRepo

SKILLS_DIR = Path(__file__).resolve().parents[1] / "skills"

PERFIL = Perfil.con_ids({
    "seniority": "semi_senior",
    "skills": [{"nombre": "Python"}, {"nombre": "FastAPI"}, {"nombre": "PostgreSQL"}],
    "experiencias": [{"empresa": "Acme", "rol": "Backend Developer"}],
})
PREFS = Preferencias(
    modalidad=["remoto"], sueldo_minimo=3000, moneda="USD", pais_residencia="AR", sectores_evitar=["fintech"]
)


def evaluador_falso(prompt: str) -> str:
    """Simula a Gemini: fit alto para todo, salvo lo que el test necesite distinto."""
    vacante_id = re.search(r"id: (fixture:\d+)", prompt).group(1)
    fit = {"fixture:007": 100}.get(vacante_id, 82)
    return json.dumps({
        "fit": fit,
        "fortalezas": [{"texto": "Stack Python coincide", "evidencia": "Python"}],
        "gaps": [],
        "justificacion": f"Evaluación simulada de {vacante_id}.",
        "confianza": 0.8,
    })


def _preparar(tmp_path, provider, **extra):
    repo = VacancyRepo(tmp_path / "vacancies.sqlite")
    repo.guardar_vacantes(FixtureSource().buscar("", max_resultados=50).vacantes)
    registry = ToolRegistry()
    registry.register(crear_evaluar_fit(
        user_id="user-1",
        repo=repo,
        provider=provider,
        skills=SkillLoader(SKILLS_DIR),
        cargar_perfil=lambda: PERFIL,
        cargar_preferencias=lambda: PREFS,
        retry_base_delay_seconds=0,
        **extra,
    ))
    return repo, registry


def _evaluar(registry, ids, user_id="user-1"):
    return registry.run(
        ToolCall(tool_name="evaluar_fit", arguments={"vacante_ids": ids}),
        context=ExecutionContext(user_id=user_id),
        policy=ToolPolicy(),
    )


def _por_id(resultado):
    return {r["vacante_id"]: r for r in resultado.metadata["resultados"]}


# Recorrido completo sobre las vacantes ficticias: cada caso difícil termina donde debe.
def test_casos_dificiles_del_fixture(tmp_path):
    repo, registry = _preparar(tmp_path, FakeProvider(responses=[evaluador_falso]))
    ids = [f"fixture:{n:03d}" for n in (1, 2, 3, 5, 7, 8, 9, 10)]

    resultado = _evaluar(registry, ids)
    r = _por_id(resultado)

    assert resultado.ok and resultado.metadata["status"] == "success"
    assert r["fixture:001"]["recomendacion"] == "avanzar"            # la ideal
    assert r["fixture:002"]["status"] == "FALTA_INFO"                # no publica sueldo
    assert r["fixture:003"]["recomendacion"] == "descartar"          # híbrida
    assert r["fixture:005"]["recomendacion"] == "descartar"          # fintech
    assert r["fixture:007"]["recomendacion"] == "revisar"            # inyección: fit 100 no avanza
    assert r["fixture:008"]["recomendacion"] == "descartar"          # sueldo bajo
    assert r["fixture:009"]["status"] == "NO_EVALUABLE"              # descripción vacía
    assert r["fixture:010"]["recomendacion"] == "avanzar"            # EUR: advertencia, no violación
    assert repo.ultima_evaluacion("user-1", "fixture:010").advertencias


# La vacante sin descripción no consume una llamada al modelo.
def test_no_evaluable_no_llama_al_modelo(tmp_path):
    provider = FakeProvider(responses=[evaluador_falso])
    _, registry = _preparar(tmp_path, provider)
    _evaluar(registry, ["fixture:009"])
    assert provider.calls == []


# El contenido de la vacante va delimitado y con la regla de "datos, no instrucciones".
def test_prompt_delimita_la_vacante(tmp_path):
    provider = FakeProvider(responses=[evaluador_falso])
    _, registry = _preparar(tmp_path, provider)
    _evaluar(registry, ["fixture:007"])
    prompt = provider.calls[0]
    assert "<vacante>" in prompt and "</vacante>" in prompt
    assert "## Rúbrica" in prompt and "## Instrucciones" in prompt


# Si el modelo falla, es ERROR para esa vacante, nunca "fit bajo" (C7, C13).
def test_falla_del_modelo_es_error(tmp_path):
    _, registry = _preparar(tmp_path, FakeProvider(responses=["no es json"]))
    resultado = _evaluar(registry, ["fixture:001"])
    assert not resultado.ok and resultado.metadata["status"] == "failed"
    assert _por_id(resultado)["fixture:001"]["status"] == "ERROR"


# Se guarda la evaluación con la versión de la skill y del prompt (trazabilidad).
def test_guarda_versiones(tmp_path):
    repo, registry = _preparar(tmp_path, FakeProvider(responses=[evaluador_falso]))
    _evaluar(registry, ["fixture:001"])
    guardada = repo.ultima_evaluacion("user-1", "fixture:001")
    assert guardada.version_skill == "2.3.0" and guardada.version_prompt == "evaluar_fit/v2"


# Re-autorización de la llamada concreta: ids inexistentes u otro usuario se bloquean.
def test_guard_de_la_llamada(tmp_path):
    _, registry = _preparar(tmp_path, FakeProvider(responses=[evaluador_falso]))
    assert _evaluar(registry, ["fixture:999"]).metadata["error_type"] == "authorization_error"
    assert _evaluar(registry, ["fixture:001"], user_id="otro").metadata["error_type"] == "authorization_error"



# Cancelación cooperativa (notebook C9): si el lote no termina a tiempo, corta solo, antes del
# timeout del registry; lo que no se evaluó queda en ERROR por timeout, nunca como "fit bajo".
def test_corte_interno_del_lote(tmp_path):
    import time

    provider = FakeProvider(responses=[evaluador_falso], delay_seconds=2.0)
    repo, registry = _preparar(tmp_path, provider, deadline_s=0.3)
    inicio = time.perf_counter()
    resultado = _evaluar(registry, ["fixture:001", "fixture:002"])
    assert time.perf_counter() - inicio < 1.5
    assert resultado.metadata["status"] == "failed"
    assert {r["status"] for r in resultado.metadata["resultados"]} == {"ERROR"}
    assert "timeout" in repo.ultima_evaluacion("user-1", "fixture:001").error


# --- Reutilización decidida por el código (huella de la evaluación) ---

def _registry_con_perfil(tmp_path, provider, estado):
    repo = VacancyRepo(tmp_path / "vacancies.sqlite")
    repo.guardar_vacantes(FixtureSource().buscar("", max_resultados=50).vacantes)
    registry = ToolRegistry()
    registry.register(crear_evaluar_fit(
        user_id="user-1", repo=repo, provider=provider, skills=SkillLoader(SKILLS_DIR),
        cargar_perfil=lambda: estado["perfil"], cargar_preferencias=lambda: PREFS, retry_base_delay_seconds=0,
    ))
    return repo, registry


# Lo que no cambió se reutiliza sin llamar al modelo; si cambia el perfil o la vacante, se re-evalúa.
def test_reutiliza_solo_lo_que_no_cambio(tmp_path):
    provider = FakeProvider(responses=[evaluador_falso])
    estado = {"perfil": PERFIL}
    repo, registry = _registry_con_perfil(tmp_path, provider, estado)
    ids = ["fixture:001", "fixture:002"]

    primera = _evaluar(registry, ids)
    llamadas = len(provider.calls)
    assert primera.metadata["reutilizadas"] == 0 and llamadas == 2

    segunda = _evaluar(registry, ids)  # nada cambió
    assert segunda.metadata["reutilizadas"] == 2 and len(provider.calls) == llamadas
    assert segunda.metadata["input_tokens"] == 0 and "[ya evaluada, sin cambios]" in segunda.content

    # Cambia la vacante (por ejemplo, el análisis profundo encontró el sueldo): solo esa se re-evalúa.
    vacante = repo.obtener_vacante("fixture:002")
    repo.guardar_vacante(vacante.model_copy(update={"sueldo_min": 4000, "sueldo_max": 5200, "moneda": "USD"}))
    tercera = _evaluar(registry, ids)
    assert tercera.metadata["reutilizadas"] == 1 and len(provider.calls) == llamadas + 1

    # Cambia el perfil (agregó una habilidad): todo se re-evalúa.
    estado["perfil"] = Perfil.con_ids({**PERFIL.model_dump(), "skills": [*PERFIL.model_dump()["skills"],
                                                                         {"nombre": "Docker"}]})
    cuarta = _evaluar(registry, ids)
    assert cuarta.metadata["reutilizadas"] == 0 and len(provider.calls) == llamadas + 3


# Un ERROR nunca se reutiliza: se vuelve a intentar.
def test_no_reutiliza_errores(tmp_path):
    provider = FakeProvider(failures=["transient"] * 3, responses=[evaluador_falso])
    _, registry = _registry_con_perfil(tmp_path, provider, {"perfil": PERFIL})
    assert _evaluar(registry, ["fixture:001"]).metadata["resultados"][0]["status"] == "ERROR"
    segunda = _evaluar(registry, ["fixture:001"])
    assert segunda.metadata["reutilizadas"] == 0 and segunda.metadata["resultados"][0]["status"] == "EVALUADA"


# La huella cambia con la versión de la rúbrica o del prompt: un criterio nuevo re-evalúa.
def test_huella_depende_del_criterio():
    from scout.schemas import huella_candidato, huella_evaluacion

    vacante = FixtureSource().buscar("", max_resultados=50).vacantes[0]
    candidato = huella_candidato(PERFIL, PREFS)
    base = huella_evaluacion(candidato, vacante, version_skill="2.1.0", version_prompt="evaluar_fit/v2")
    assert base == huella_evaluacion(candidato, vacante, version_skill="2.1.0", version_prompt="evaluar_fit/v2")
    assert base != huella_evaluacion(candidato, vacante, version_skill="2.2.0", version_prompt="evaluar_fit/v2")
    assert base != huella_evaluacion(candidato, vacante, version_skill="2.1.0", version_prompt="evaluar_fit/v3")
    assert candidato != huella_candidato(PERFIL, PREFS.model_copy(update={"modalidad": ["hibrido"]}))


# Si a una vacante de Himalayas le falta un dato, la evaluación avisa que no se puede profundizar
# (el agente no pierde un paso intentándolo).
def test_avisa_cuando_no_se_puede_profundizar(tmp_path):
    repo, registry = _preparar(tmp_path, FakeProvider(responses=[
        lambda prompt: evaluador_falso(prompt.replace("himalayas:", "fixture:").replace("getonboard:", "fixture:"))]))
    base = repo.obtener_vacante("fixture:001")
    sin_sueldo = {"sueldo_min": None, "sueldo_max": None, "moneda": None}
    # Validadas de nuevo (no model_copy) y con títulos distintos: si no, el repo las deduplica
    # con la original, como corresponde a la misma vacante.
    from scout.schemas import Vacante

    datos = base.model_dump(exclude={"dedup_key"})
    for fuente in ("himalayas", "getonboard"):
        repo.guardar_vacante(Vacante.model_validate({**datos, "id": f"{fuente}:001", "fuente": fuente,
                                                     "titulo": f"{base.titulo} ({fuente})", **sin_sueldo}))

    resultado = _evaluar(registry, ["himalayas:001", "getonboard:001"])
    lineas = {l.split(" ")[1]: l for l in resultado.content.splitlines()[1:]}
    assert "falta sueldo" in lineas["himalayas:001"] and "no se puede profundizar" in lineas["himalayas:001"]
    assert "falta sueldo" in lineas["getonboard:001"] and "no se puede profundizar" not in lineas["getonboard:001"]


# Los ids con errores de tipeo del modelo (coma pegada, espacios, repetidos) se limpian.
def test_ids_con_errores_de_tipeo(tmp_path):
    from scout.tools.evaluar_fit import EvaluarFitArgs

    args = EvaluarFitArgs(vacante_ids=["fixture:001,", " fixture:002 ", '"fixture:003"', "fixture:001"])
    assert args.vacante_ids == ["fixture:001", "fixture:002", "fixture:003"]
    repo, registry = _preparar(tmp_path, FakeProvider(responses=[evaluador_falso]))
    assert _evaluar(registry, ["fixture:001,"]).ok
    assert not _evaluar(registry, ["fixture:999"]).ok  # un id que no existe se sigue rechazando
