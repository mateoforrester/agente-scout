"""Servicio sin HTTP (C14 "Comprobación 2"), progreso en vivo y mínimo privilegio por skill."""

from datetime import datetime, timedelta, timezone
import json

import pytest

from scout.agent import AgentDecision, ScoutAgent, ScriptedDecider
from scout.app_factory import AgenteArmado
from scout.config import ScoutSettings
from scout.demo import perfil_demo, proveedor_demo
from scout.hitl import DecisionMismatchError, HumanDecision
from scout.schemas import Preferencias
from scout.servicio import ScoutService, TransicionInvalidaError
from scout.sources import FixtureSource
from scout.sources.detalle import FixtureDetalleFetcher


def _agente(tmp_path, decider=None) -> ScoutAgent:
    agente = ScoutAgent(ScoutSettings(scout_data_dir=tmp_path, scout_offline=True), "local",
                        provider=proveedor_demo(), decider=decider, sources=[FixtureSource()],
                        fetcher=FixtureDetalleFetcher())
    agente.memory.guardar_perfil(perfil_demo())
    agente.memory.guardar_preferencias(Preferencias(pais_residencia="AR"))
    return agente


def _decision(pendiente: dict, decision: str, **extra) -> HumanDecision:
    return HumanDecision(decision=decision, actor="test", action_id=pendiente["action_id"],
                         proposal_version=pendiente["version"], args_hash=pendiente["args_hash"], **extra)


# La capacidad funciona sin API: el servicio se usa desde Python y el estado sobrevive a un
# servicio nuevo sobre la misma carpeta (C14 Comprobaciones 2 y 3).
def test_servicio_sin_http_y_persistencia(tmp_path):
    servicio = ScoutService(armado=AgenteArmado(_agente(tmp_path), False, False))
    conv = servicio.crear_conversacion()["conv_id"]
    run = servicio.pedir(conv, "buscame algo de atención al cliente")
    assert run["estado"] == "esperando_decision"
    with pytest.raises(DecisionMismatchError):
        servicio.decidir(run["run_id"], _decision({**run["pendiente"], "version": 7}, "approve"))
    servicio.close()

    reabierto = ScoutService(armado=AgenteArmado(_agente(tmp_path), False, False))
    recuperado = reabierto.leer_run(run["run_id"])
    assert recuperado["pendiente"]["action_id"] == run["pendiente"]["action_id"]
    terminado = reabierto.decidir(run["run_id"], _decision(recuperado["pendiente"], "reject"))
    assert terminado["estado"] == "terminado"
    with pytest.raises(TransicionInvalidaError):
        reabierto.decidir(run["run_id"], _decision(recuperado["pendiente"], "reject"))
    with pytest.raises(KeyError):
        reabierto.leer_run("run-inexistente")
    reabierto.close()


# Progreso en vivo: con `al_progresar` llegan los pasos mientras trabaja y la respuesta es la
# misma que sin él. Los eventos no llevan datos personales.
def test_progreso_en_vivo(tmp_path):
    agente = _agente(tmp_path)
    eventos = []
    en_vivo = agente.pedir("buscame algo de atención al cliente", al_progresar=eventos.append)
    sin_vivo = agente.pedir("buscame algo de atención al cliente")
    assert en_vivo.estado == sin_vivo.estado == "esperando_decision"
    assert en_vivo.pendiente["tipo"] == sin_vivo.pendiente["tipo"] == "aprobar_intencion"

    progreso = [e for e in eventos if e["tipo"] == "progreso"]
    etapas = [e["etapa"] for e in progreso]
    assert etapas[0] == "preparar" and "decidir" in etapas and "tool" in etapas and "tool_resultado" in etapas
    assert {"preparar", "decidir", "ejecutar_tool"} <= {e["nodo"] for e in eventos if e["tipo"] == "nodo"}
    texto = json.dumps(eventos, ensure_ascii=False)
    assert "example.com" not in texto and "Valeria" not in texto


# Sin stream (invoke) no se emite nada: emitir fuera de LangGraph es inofensivo.
def test_emitir_fuera_del_grafo():
    from scout.agent.progreso import emitir
    emitir("prueba", "no pasa nada")


# Mínimo privilegio por skill (como `allowed_tools` del agente de referencia de C13): con la
# skill `adaptacion-cv`, buscar vacantes no está disponible y no se ejecuta.
def test_la_skill_limita_las_tools(tmp_path):
    decider = ScriptedDecider([
        AgentDecision(action="tool", tool_name="buscar_vacantes", arguments={"consulta": "atencion al cliente"}),
        AgentDecision(action="final", final_answer="Primero necesito saber para qué vacante."),
    ])
    agente = _agente(tmp_path, decider=decider)
    respuesta = agente.pedir("adaptame el cv para esa")

    trazas = agente.traces.read_all(run_id=respuesta.run_id)
    assert next(e for e in trazas if e["event"] == "skill_selected")["payload"]["skill"] == "adaptacion-cv"
    visibles = next(e for e in trazas if e["event"] == "decision")["payload"]["tools_visibles"]
    assert "buscar_vacantes" not in visibles
    bloqueada = next(e for e in trazas if e["event"] == "observation")
    assert bloqueada["payload"]["tool"] == "buscar_vacantes"
    assert bloqueada["payload"]["metadata"]["error_code"] == "unavailable_tool"
    assert "fuentes" not in bloqueada["payload"]["metadata"]  # no se consultó ninguna fuente


# Las vacantes de ejemplo no "vencen": la más nueva siempre es de ayer (bug real del 16/11).
def test_fixture_con_fechas_relativas():
    vacantes = FixtureSource().buscar("", max_resultados=50).vacantes
    mas_nueva = max(v.publicada_en for v in vacantes)
    assert timedelta(hours=20) < datetime.now(timezone.utc) - mas_nueva < timedelta(hours=28)
    # Se corren todas igual: la distancia entre fechas (lo que prueba el filtro de días) se conserva.
    originales = {v.id: v.publicada_en for v in FixtureSource(fechas_relativas=False).buscar("", max_resultados=50).vacantes}
    corrimientos = {v.publicada_en - originales[v.id] for v in vacantes}
    assert len(corrimientos) == 1
