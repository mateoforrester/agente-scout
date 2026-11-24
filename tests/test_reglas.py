"""Reglas que la documentación declara y que ningún test ejecutaba (auditoría de cobertura, 16/11).

Guards de C9, idempotencia y recovery de C11, decisiones inválidas, descartar, fallas a mitad,
límites del loop, revalidación y vacante pegada. Si alguna se rompe, salta acá.
"""

from datetime import timedelta
import json

import pytest

from scout.agent import ScoutAgent, ScriptedDecider
from scout.chat import Conversacion
from scout.config import ScoutSettings
from scout.demo import perfil_demo, proveedor_demo
from scout.hitl import DecisionMismatchError, apply_human_decision, build_action, decision_for
from scout.llm import FakeProvider
from scout.schemas import EvaluacionFit, ResultadoFit, huella_candidato, utc_now
from scout.sources import FixtureSource
from scout.sources.detalle import FixtureDetalleFetcher
from scout.tools import ExecutionContext, ToolResult
from tests.test_agent_graph import PERFIL, PREFS, _agente, _decidir, guion_completo, llm_falso

CTX = ExecutionContext(user_id="user-1")
OTRO = ExecutionContext(user_id="intruso")


def _guard(agente, tool: str):
    return agente.registry.tools[tool].authorize_guard


def _evaluada(agente, vacante_id="fixture:001", **cambios) -> ResultadoFit:
    # model_validate (no model_copy): la evaluación de prueba pasa por las mismas reglas que la real.
    base = {"vacante_id": vacante_id, "status": "EVALUADA", "recomendacion": "avanzar",
            "evaluacion": EvaluacionFit(fit=85, justificacion="Encaje alto con el perfil.", confianza=0.9),
            "candidato_hash": huella_candidato(PERFIL, PREFS)}
    resultado = ResultadoFit.model_validate({**base, **cambios})
    agente.repo.guardar_evaluacion("user-1", resultado)
    return resultado


@pytest.fixture
def agente(tmp_path):
    agente, _ = _agente(tmp_path)
    for vacante in FixtureSource().buscar("", max_resultados=50).vacantes:
        agente.repo.guardar_vacante(vacante)
    yield agente
    agente.close()


# -- Guards (C9): cada rechazo de la tool que propone adaptar el CV ----------------------

def test_proponer_acepta_una_vacante_valida(agente):
    _evaluada(agente)
    assert _guard(agente, "proponer_adaptar_cv")(CTX, {"vacante_id": "fixture:001"}) is None


@pytest.mark.parametrize("preparar, contexto, esperado", [
    (lambda a: _evaluada(a), OTRO, "no corresponde"),
    (lambda a: None, CTX, "inexistente"),
    (lambda a: (_evaluada(a), a.repo.guardar_vacante(a.repo.obtener_vacante("fixture:001").model_copy(update={"cerrada": True}))), CTX, "ya no está publicada"),
    (lambda a: (_evaluada(a), a.repo.marcar_rechazada("user-1", "fixture:001", "no")), CTX, "ya rechazó"),
    (lambda a: None, CTX, "evaluación válida"),
    (lambda a: _evaluada(a, status="ERROR", evaluacion=None, error="503", recomendacion="revisar"), CTX, "evaluación válida"),
    (lambda a: _evaluada(a, candidato_hash="otra-huella"), CTX, "antes de que cambiaran"),
    (lambda a: _evaluada(a, restricciones_violadas=["Modalidad híbrida"], recomendacion="descartar"), CTX, "viola restricciones"),
    (lambda a: _evaluada(a, recomendacion="revisar"), CTX, "Solo propongo por mi cuenta"),
])
def test_proponer_rechaza(agente, preparar, contexto, esperado):
    preparar(agente)
    vacante_id = "fixture:999" if esperado == "inexistente" else "fixture:001"
    motivo = _guard(agente, "proponer_adaptar_cv")(contexto, {"vacante_id": vacante_id})
    assert motivo is not None and esperado in motivo


def test_proponer_respeta_lo_que_pidio_el_usuario(agente):
    _evaluada(agente, recomendacion="revisar")
    pidio = ExecutionContext(user_id="user-1", pidio_adaptar=True)
    assert _guard(agente, "proponer_adaptar_cv")(pidio, {"vacante_id": "fixture:001"}) is None


@pytest.mark.parametrize("contexto, vacante_id, sin_perfil, esperado", [
    (OTRO, "fixture:001", False, "no corresponde"),
    (CTX, "fixture:001", True, "Falta el perfil"),
    (CTX, "fixture:999", False, "inexistente"),
])
def test_adaptar_cv_rechaza(tmp_path, contexto, vacante_id, sin_perfil, esperado):
    agente, _ = _agente(tmp_path, con_perfil=not sin_perfil)
    for vacante in FixtureSource().buscar("", max_resultados=50).vacantes:
        agente.repo.guardar_vacante(vacante)
    motivo = _guard(agente, "adaptar_cv")(contexto, {"vacante_id": vacante_id})
    assert motivo is not None and esperado in motivo


def test_adaptar_cv_rechaza_cerrada(agente):
    agente.repo.guardar_vacante(agente.repo.obtener_vacante("fixture:001").model_copy(update={"cerrada": True}))
    assert "ya no está publicada" in _guard(agente, "adaptar_cv")(CTX, {"vacante_id": "fixture:001"})


@pytest.mark.parametrize("contexto, vacante_id, esperado", [
    (OTRO, "fixture:001", "no corresponde"),
    (CTX, "fixture:999", "inexistente"),
    (CTX, "fixture:001", "No hay un borrador"),
])
def test_guardar_cv_rechaza(agente, contexto, vacante_id, esperado):
    motivo = _guard(agente, "guardar_cv")(contexto, {"vacante_id": vacante_id})
    assert motivo is not None and esperado in motivo


# -- Decisión humana (C11): identidad, hash y edición --------------------------------------

def test_decision_humana_valida_identidad_hash_y_edicion():
    accion = build_action(tool_name="guardar_cv", args={"contenido": "CV v1 " * 5}, rationale="revisión")
    otra = build_action(tool_name="guardar_cv", args={"contenido": "CV v1 " * 5}, rationale="revisión")
    with pytest.raises(DecisionMismatchError, match="action_id"):
        apply_human_decision(accion, decision_for(otra, "approve", actor="usuario"))
    falsa = decision_for(accion, "approve", actor="usuario").model_copy(update={"args_hash": "otro"})
    with pytest.raises(DecisionMismatchError, match="args_hash"):
        apply_human_decision(accion, falsa)
    with pytest.raises(ValueError, match="requiere edited_args"):
        apply_human_decision(accion, decision_for(accion, "edit", actor="usuario"))
    with pytest.raises(ValueError, match="no editables"):
        apply_human_decision(accion, decision_for(accion, "edit", actor="usuario", edited_args={"vacante_id": "x"}),
                             editable_fields={"contenido"})


# -- HITL en el grafo ------------------------------------------------------------------------

def test_aprobacion_vieja_en_la_primera_pausa_vuelve_a_pedir(tmp_path):
    agente, _ = _agente(tmp_path)
    r1 = agente.pedir("buscame vacantes de backend python")
    vieja = _decidir(r1.pendiente, "approve")
    vieja["proposal_version"] = 7
    r2 = agente.responder(r1.run_id, vieja)
    assert r2.estado == "esperando_decision" and r2.pendiente["tipo"] == "aprobar_intencion"
    assert "proposal_version" in r2.pendiente["error"]
    assert agente.repo.ultimo_cv("user-1", "fixture:001") is None  # no se generó nada


def test_descartar_el_cv(tmp_path):
    agente, _ = _agente(tmp_path)
    r1 = agente.pedir("buscame vacantes de backend python")
    r2 = agente.responder(r1.run_id, _decidir(r1.pendiente, "approve"))
    assert r2.pendiente["tipo"] == "revisar_cv"
    agente.responder(r1.run_id, _decidir(r2.pendiente, "reject"))
    assert agente.repo.ultimo_cv("user-1", "fixture:001", estado="final") is None
    assert agente.repo.ultimo_cv("user-1", "fixture:001", estado="descartado") is not None


# Recovery (C11 p11-12): si la app se cae después de guardar el CV y antes del checkpoint, al
# retomar desde ese punto el efecto ya confirmado NO se repite.
def test_efecto_confirmado_no_se_repite_al_retomar(tmp_path):
    agente, _ = _agente(tmp_path)
    r1 = agente.pedir("buscame vacantes de backend python")
    r2 = agente.responder(r1.run_id, _decidir(r1.pendiente, "approve"))
    agente.responder(r1.run_id, _decidir(r2.pendiente, "approve"))
    final = agente.repo.ultimo_cv("user-1", "fixture:001", estado="final")
    assert final is not None

    config = agente._config(r1.run_id)
    antes_de_guardar = next(s for s in agente.graph.get_state_history(config) if s.next == ("guardar_cv",))
    agente.graph.invoke(None, antes_de_guardar.config)  # "retomar" desde antes del efecto

    resultados = [e["payload"]["result"] for e in agente.traces.read_all(run_id=r1.run_id)
                  if e["event"] == "execution_result" and e["payload"]["tool"] == "guardar_cv"]
    assert resultados[-1] == "already_confirmed"
    assert agente.repo.ultimo_cv("user-1", "fixture:001", estado="final").version == final.version


# -- Fallas a mitad: el agente avisa y sigue --------------------------------------------------

def test_falla_al_generar_el_cv(tmp_path):
    def llm_sin_cv(prompt: str) -> str:
        return "esto no es JSON" if "Perfil del candidato (con ids)" in prompt else llm_falso(prompt)

    config = ScoutSettings(scout_data_dir=tmp_path, scout_offline=True)
    agente = ScoutAgent(config, "user-1", provider=FakeProvider(responses=[llm_sin_cv]),
                        decider=ScriptedDecider(guion_completo()), sources=[FixtureSource()],
                        fetcher=FixtureDetalleFetcher())
    agente.memory.guardar_perfil(PERFIL)
    agente.memory.guardar_preferencias(PREFS)
    r1 = agente.pedir("buscame vacantes de backend python")
    r2 = agente.responder(r1.run_id, _decidir(r1.pendiente, "approve"))
    assert r2.estado == "terminado" and r2.pendiente is None
    eventos = agente.traces.read_all(run_id=r1.run_id)
    generar = [e for e in eventos if e["event"] == "execution_result" and e["payload"]["tool"] == "adaptar_cv"]
    assert generar and generar[-1]["payload"]["ok"] is False
    assert agente.repo.ultimo_cv("user-1", "fixture:001") is None


def test_falla_al_guardar_el_cv(tmp_path):
    agente, _ = _agente(tmp_path)
    r1 = agente.pedir("buscame vacantes de backend python")
    r2 = agente.responder(r1.run_id, _decidir(r1.pendiente, "approve"))
    agente.registry.tools["guardar_cv"].fn = lambda args: ToolResult(
        ok=False, content="disco lleno", metadata={"status": "failed", "error_code": "io_error"})
    r3 = agente.responder(r1.run_id, _decidir(r2.pendiente, "approve"))
    assert r3.estado == "terminado"
    assert agente.repo.ultimo_cv("user-1", "fixture:001", estado="final") is None
    assert agente.repo.accion_ejecutada(r2.pendiente["accion"]["idempotency_key"]) is None  # no quedó confirmado


# -- Límites del loop (C9 p15) ----------------------------------------------------------------

def test_limite_de_tools(tmp_path):
    agente, _ = _agente(tmp_path, scout_max_tool_calls=1)
    assert agente.pedir("buscame vacantes de backend python").stop_reason == "budget"


def test_limite_de_tiempo(tmp_path):
    agente, _ = _agente(tmp_path, scout_run_timeout_seconds=0.000001)
    assert agente.pedir("buscame vacantes de backend python").stop_reason == "timeout"


def test_preferencias_vencidas_no_busca(tmp_path):
    agente, decider = _agente(tmp_path, con_perfil=False)
    agente.memory.guardar_perfil(PERFIL)
    agente.memory.guardar_preferencias(PREFS, now=utc_now() - timedelta(days=400))
    respuesta = agente.pedir("buscame vacantes de backend python")
    assert respuesta.stop_reason == "preferencias_vencidas" and decider.vistas == []


# -- Revalidación: una fuente que no deja leer su página no bloquea -----------------------------

def test_revalidacion_salteada_para_himalayas(tmp_path):
    agente, _ = _agente(tmp_path)
    r1 = agente.pedir("buscame vacantes de backend python")
    agente.responder(r1.run_id, _decidir(r1.pendiente, "reject"))
    agente.repo.guardar_vacante(agente.repo.obtener_vacante("fixture:001").model_copy(update={"fuente": "himalayas"}))
    r2 = agente.adaptar_cv("fixture:001")
    assert r2.pendiente["tipo"] == "revisar_cv"  # siguió y generó el CV
    assert "revalidation_skipped" in [e["event"] for e in agente.traces.read_all(run_id=r2.run_id)]


# -- Vacante pegada a mano, de punta a punta en el chat ---------------------------------------

def test_vacante_pegada_queda_evaluada_en_el_chat(tmp_path):
    agente = ScoutAgent(ScoutSettings(scout_data_dir=tmp_path, scout_offline=True), "u1",
                        provider=proveedor_demo(), sources=[FixtureSource()], fetcher=FixtureDetalleFetcher())
    agente.memory.guardar_perfil(perfil_demo())
    chat = Conversacion(agente, agente.repo.crear_conversacion("u1"))
    vacante = chat.pegar_vacante("Operador/a de atención al cliente. Atención telefónica y chat, uso de CRM, "
                                 "registro de reclamos. Trabajo remoto desde Argentina, jornada completa.")
    ultimo = chat.mensajes()[-1]
    assert ultimo["tipo"] == "vacantes" and ultimo["datos"]["ids"] == [vacante.id]
    assert agente.repo.ultima_evaluacion("u1", vacante.id) is not None
    assert json.dumps(ultimo, ensure_ascii=False).count(vacante.id) >= 1


# "Analizar a fondo" solo se ofrece si hay una vacante con datos faltantes cuya página se puede
# leer: las de Himalayas no (su página bloquea la lectura), así el agente no pierde un paso.
class _FuenteSinSueldo(FixtureSource):
    def __init__(self, prefijo: str):
        super().__init__()
        self.prefijo = prefijo

    def buscar(self, consulta, *, max_resultados=20):
        resultado = super().buscar(consulta, max_resultados=max_resultados)
        resultado.vacantes = [v.model_copy(update={"id": f"{self.prefijo}:{v.id.split(':')[1]}", "fuente": self.prefijo,
                                                   "sueldo_min": None, "sueldo_max": None, "moneda": None})
                              for v in resultado.vacantes]
        return resultado


@pytest.mark.parametrize("prefijo, se_ofrece", [("himalayas", False), ("getonboard", True)])
def test_profundizar_solo_si_se_puede_leer(tmp_path, prefijo, se_ofrece):
    from scout.agent import AgentDecision

    def evaluar(vista):
        busqueda = next(o for o in vista.observaciones if o["tool"] == "buscar_vacantes")
        return AgentDecision(action="tool", tool_name="evaluar_fit", arguments={"vacante_ids": busqueda["metadata"]["vacante_ids"]})

    pasos = [AgentDecision(action="tool", tool_name="buscar_vacantes", arguments={"consulta": "python"}), evaluar,
             AgentDecision(action="final", final_answer="Listo.")]
    config = ScoutSettings(scout_data_dir=tmp_path, scout_offline=True)
    agente = ScoutAgent(config, "user-1", provider=FakeProvider(responses=[llm_falso]), decider=ScriptedDecider(pasos),
                        sources=[_FuenteSinSueldo(prefijo)], fetcher=FixtureDetalleFetcher())
    agente.memory.guardar_perfil(PERFIL)
    agente.memory.guardar_preferencias(PREFS)  # con sueldo mínimo: sin sueldo publicado queda FALTA_INFO
    respuesta = agente.pedir("buscame vacantes de backend python")

    decisiones = [e["payload"] for e in agente.traces.read_all(run_id=respuesta.run_id) if e["event"] == "decision"]
    falta = [o for o in agente.traces.read_all(run_id=respuesta.run_id)
             if o["event"] == "observation" and o["payload"]["tool"] == "evaluar_fit"][0]["payload"]["metadata"]["resultados"]
    assert any(r.get("falta_info") for r in falta)  # hay vacantes con el sueldo faltante
    assert ("analizar_vacante_profundo" in decisiones[2]["tools_visibles"]) is se_ofrece
