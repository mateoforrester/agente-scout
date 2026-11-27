import json

import pytest

from scout.agent import AgentDecision, ScoutAgent, ScriptedDecider
from scout.config import ScoutSettings
from scout.agent.hitl import ProposedAction, decision_for
from scout.llm import FakeProvider
from scout.schemas import Perfil, Preferencias
from scout.sources import FixtureSource
from scout.sources.detalle import FixtureDetalleFetcher

PERFIL = Perfil.con_ids({
    "nombre": "Ana Pérez",
    "seniority": "semi_senior",
    "skills": [{"nombre": "Python"}, {"nombre": "FastAPI"}, {"nombre": "PostgreSQL"}],
    "experiencias": [{"empresa": "Acme", "rol": "Backend Developer",
                      "descripcion": "Participé en el desarrollo de APIs REST con FastAPI y PostgreSQL."}],
})
PREFS = Preferencias(modalidad=["remoto"], sueldo_minimo=3000, moneda="USD", pais_residencia="AR",
                     sectores_evitar=["fintech"])
CV_GENERADO = json.dumps({
    "resumen": "Desarrolladora backend con experiencia en APIs REST con Python y FastAPI.",
    "skills_ids": ["skill_python", "skill_fastapi"],
    "experiencias": [{"id": "exp_1", "bullets": ["Participé en el desarrollo de APIs REST con FastAPI"]}],
})


def llm_falso(prompt: str) -> str:
    """Un solo fake para todas las llamadas al modelo de las tools."""
    if "## Checklist" in prompt:
        return json.dumps({"aprobado": True, "observaciones": []})
    if "Perfil del candidato (con ids)" in prompt:
        return CV_GENERADO
    return json.dumps({"fit": 85, "justificacion": "Stack Python y FastAPI coincide.", "confianza": 0.85})


def ids_de_busqueda(vista):
    busqueda = next(o for o in vista.observaciones if o["tool"] == "buscar_vacantes")
    return busqueda["metadata"]["vacante_ids"]


def guion_completo():
    return [
        AgentDecision(action="tool", tool_name="buscar_vacantes", arguments={"consulta": "python"}),
        lambda vista: AgentDecision(action="tool", tool_name="evaluar_fit", arguments={"vacante_ids": ids_de_busqueda(vista)}),
        AgentDecision(action="tool", tool_name="proponer_adaptar_cv",
                      arguments={"vacante_id": "fixture:001", "motivo": "Fit alto y cumple restricciones"}),
        AgentDecision(action="final", final_answer="Te propuse adaptar el CV para la vacante de Andes Labs."),
    ]


def _agente(tmp_path, pasos=None, *, con_perfil=True, **settings):
    config = ScoutSettings(scout_data_dir=tmp_path, scout_offline=True, **settings)
    decider = ScriptedDecider(pasos if pasos is not None else guion_completo())
    agente = ScoutAgent(config, "user-1", provider=FakeProvider(responses=[llm_falso]), decider=decider,
                        sources=[FixtureSource()], fetcher=FixtureDetalleFetcher())
    if con_perfil:
        agente.memory.guardar_perfil(PERFIL)
        agente.memory.guardar_preferencias(PREFS)
    return agente, decider


def _decidir(pendiente: dict, decision: str, **kwargs) -> dict:
    accion = ProposedAction(**pendiente["accion"])
    return decision_for(accion, decision, actor="usuario", **kwargs).model_dump()


# Sin perfil el agente no busca: pide el CV (preparación).
def test_sin_perfil_pide_el_cv(tmp_path):
    agente, decider = _agente(tmp_path, con_perfil=False)
    respuesta = agente.pedir("buscame vacantes")
    assert respuesta.estado == "terminado" and respuesta.stop_reason == "sin_perfil"
    assert "CV" in respuesta.respuesta and decider.vistas == []


# Recorrido completo: el agente propone, pausa, el usuario aprueba, se genera el CV,
# pausa de nuevo, el usuario lo acepta y queda guardado como versión final.
def test_recorrido_completo_con_dos_pausas(tmp_path):
    agente, _ = _agente(tmp_path)

    r1 = agente.pedir("buscame vacantes de backend python")
    assert r1.estado == "esperando_decision" and r1.pendiente["tipo"] == "aprobar_intencion"
    assert r1.pendiente["vacante"]["id"] == "fixture:001"
    assert agente.repo.ultimo_cv("user-1", "fixture:001") is None  # nada generado antes de aprobar

    r2 = agente.responder(r1.run_id, _decidir(r1.pendiente, "approve"))
    assert r2.estado == "esperando_decision" and r2.pendiente["tipo"] == "revisar_cv"
    assert "Backend Developer · Acme" in r2.pendiente["accion"]["args"]["contenido"]

    r3 = agente.responder(r1.run_id, _decidir(r2.pendiente, "approve"))
    assert r3.estado == "terminado" and "Andes Labs" in r3.respuesta
    assert agente.repo.ultimo_cv("user-1", "fixture:001", estado="final") is not None

    eventos = [e["event"] for e in agente.traces.read_all(run_id=r1.run_id)]
    for esperado in ["decision", "observation", "approval_requested", "human_decision",
                     "policy_authorized", "cv_generated", "cv_saved", "run_completed"]:
        assert esperado in eventos


# Antes de evaluar, el modelo no ve las tools de profundizar ni de proponer; nunca ve
# adaptar_cv (draft): solo puede proponerla (allowed_tools por paso).
def test_tools_visibles_por_paso(tmp_path):
    agente, decider = _agente(tmp_path)
    agente.pedir("buscame vacantes")
    primera = {d["name"] for d in decider.vistas[0].declarations}
    despues = {d["name"] for d in decider.vistas[2].declarations}
    assert primera == {"buscar_vacantes", "evaluar_fit"}
    assert {"proponer_adaptar_cv", "analizar_vacante_profundo"} <= despues
    assert "adaptar_cv" not in primera | despues


# Rechazar la propuesta: no se genera nada, la vacante queda rechazada y el agente sigue.
def test_rechazar_propuesta(tmp_path):
    agente, decider = _agente(tmp_path)
    r1 = agente.pedir("buscame vacantes")

    r2 = agente.responder(r1.run_id, _decidir(r1.pendiente, "reject", comment="no me gusta la empresa"))

    assert r2.estado == "terminado"
    assert agente.repo.fue_rechazada("user-1", "fixture:001")
    assert agente.repo.ultimo_cv("user-1", "fixture:001") is None
    ultima_obs = decider.vistas[-1].observaciones[-1]
    assert "rechazó" in ultima_obs["content"] and "no me gusta la empresa" in ultima_obs["content"]


# Editar el CV: crea una versión nueva, se valida solo para avisar y vuelve a revisión.
def test_editar_cv_avisa_y_vuelve_a_revision(tmp_path):
    agente, _ = _agente(tmp_path)
    r1 = agente.pedir("buscame vacantes")
    r2 = agente.responder(r1.run_id, _decidir(r1.pendiente, "approve"))

    editado = r2.pendiente["accion"]["args"]["contenido"] + "\n- Experiencia con Kubernetes"
    r3 = agente.responder(r1.run_id, _decidir(r2.pendiente, "edit", edited_args={"contenido": editado}))

    assert r3.pendiente["tipo"] == "revisar_cv" and r3.pendiente["accion"]["version"] == 2
    assert any("Kubernetes" in a for a in r3.pendiente["advertencias"])
    # El usuario ve qué cambió (diffs); la traza registra solo cuántas líneas.
    assert "+- Experiencia con Kubernetes" in r3.pendiente["diff"] and r2.pendiente["diff"] is None
    editado_evt = next(e for e in agente.traces.read_all(run_id=r1.run_id) if e["event"] == "proposal_edited")
    assert editado_evt["payload"]["lineas_agregadas"] == 1 and "Kubernetes" not in str(editado_evt["payload"])

    r4 = agente.responder(r1.run_id, _decidir(r3.pendiente, "approve"))
    final = agente.repo.ultimo_cv("user-1", "fixture:001", estado="final")
    assert r4.estado == "terminado" and "Kubernetes" in final.contenido and final.version == 2


# Una decisión sobre una versión vieja se rechaza y se vuelve a pedir.
def test_decision_sobre_version_vieja(tmp_path):
    agente, _ = _agente(tmp_path)
    r1 = agente.pedir("buscame vacantes")
    r2 = agente.responder(r1.run_id, _decidir(r1.pendiente, "approve"))
    v1 = r2.pendiente
    r3 = agente.responder(r1.run_id, _decidir(v1, "edit", edited_args={"contenido": "CV editado por mí, versión 2"}))

    r4 = agente.responder(r1.run_id, _decidir(v1, "approve"))  # aprueba la v1, ya reemplazada

    assert r4.estado == "esperando_decision" and "obsoleta" in r4.pendiente["error"]
    assert agente.repo.ultimo_cv("user-1", "fixture:001", estado="final") is None
    assert r3.pendiente["accion"]["version"] == 2


# Pedido explícito (botón "Adaptar CV"): no se repregunta la intención, pero el CV sí se revisa.
def test_pedido_explicito(tmp_path):
    agente, decider = _agente(tmp_path, pasos=[])
    agente.repo.guardar_vacantes(FixtureSource().buscar("", max_resultados=50).vacantes)
    r1 = agente.adaptar_cv("fixture:002")
    assert r1.pendiente["tipo"] == "revisar_cv"
    eventos = agente.traces.read_all(run_id=r1.run_id)
    assert any(e["event"] == "human_decision" and e["payload"]["origin"] == "explicit_request" for e in eventos)

    r2 = agente.responder(r1.run_id, _decidir(r1.pendiente, "approve"))
    assert r2.estado == "terminado" and decider.vistas == []


# Aunque el usuario lo pida, la policy vuelve a autorizar: una vacante inexistente se
# bloquea y la respuesta explica por qué.
def test_pedido_explicito_bloqueado_por_policy(tmp_path):
    agente, _ = _agente(tmp_path, pasos=[])
    respuesta = agente.adaptar_cv("fixture:999")
    assert respuesta.estado == "terminado" and "Vacante inexistente" in respuesta.respuesta
    eventos = [e["event"] for e in agente.traces.read_all(run_id=respuesta.run_id)]
    assert "policy_denied" in eventos


# El historial del chat llega al agente compactado: puede entender "sí, la de Andes Labs".
def test_historial_del_chat_llega_al_agente(tmp_path):
    agente, decider = _agente(tmp_path, pasos=[AgentDecision(action="final", final_answer="Ok.")])
    historial = [{"role": "user", "content": f"mensaje viejo {i}"} for i in range(8)]
    historial.append({"role": "assistant", "content": "Te recomiendo Backend Developer Python · Andes Labs"})

    agente.pedir("sí, adaptame el CV para esa", historial=historial)

    contexto = decider.vistas[0].contexto
    resumen = contexto.split("## Resumen de la conversación")[1].split("## Mensajes recientes")[0]
    recientes = contexto.split("## Mensajes recientes")[1].split("## Pedido del usuario")[0]
    assert "Resumen acumulado" in resumen and "mensaje viejo 0" in resumen
    assert "Andes Labs" in recientes  # la ventana reciente queda intacta


# Límite de pasos: el loop del agente siempre termina.
def test_limite_de_pasos(tmp_path):
    buscar = AgentDecision(action="tool", tool_name="buscar_vacantes", arguments={"consulta": "python"})
    agente, _ = _agente(tmp_path, pasos=[buscar] * 10, scout_max_steps=3)
    respuesta = agente.pedir("buscame vacantes")
    assert respuesta.stop_reason == "max_steps" and "máximo de pasos" in respuesta.respuesta


# Durabilidad: se cierra la app con una aprobación pendiente y se retoma después.
def test_retomar_despues_de_cerrar(tmp_path):
    agente, _ = _agente(tmp_path)
    r1 = agente.pedir("buscame vacantes")
    agente.close()

    nuevo, _ = _agente(tmp_path, pasos=[AgentDecision(action="final", final_answer="Listo.")], con_perfil=False)
    pendientes = nuevo.pendientes()
    assert [run_id for run_id, _ in pendientes] == [r1.run_id]

    r2 = nuevo.responder(r1.run_id, _decidir(pendientes[0][1], "approve"))
    assert r2.pendiente["tipo"] == "revisar_cv"


# Doble click: reanudar dos veces con la misma aprobación no guarda dos veces.
def test_doble_click_no_duplica(tmp_path):
    agente, _ = _agente(tmp_path)
    r1 = agente.pedir("buscame vacantes")
    r2 = agente.responder(r1.run_id, _decidir(r1.pendiente, "approve"))
    aprobacion = _decidir(r2.pendiente, "approve")

    agente.responder(r1.run_id, aprobacion)
    agente.responder(r1.run_id, aprobacion)

    finales = [e for e in agente.traces.read_all(run_id=r1.run_id) if e["event"] == "cv_saved"]
    assert len(finales) == 1


# La skill se elige en la preparación, entra al contexto del agente y queda en la traza.
def test_skill_en_el_contexto_del_agente(tmp_path):
    agente, decider = _agente(tmp_path)
    r1 = agente.pedir("buscame vacantes de backend python")

    assert "## Skill: busqueda-laboral" in decider.vistas[0].contexto
    eventos = agente.traces.read_all(run_id=r1.run_id)
    seleccion = next(e for e in eventos if e["event"] == "skill_selected")
    assert seleccion["payload"]["skill"] == "busqueda-laboral" and seleccion["payload"]["reason"] == "selected"
    # evaluar_fit leyó la rúbrica como recurso de la skill: también queda registrado.
    recursos = [e["payload"]["resource"] for e in eventos if e["event"] == "skill_resource_load"]
    assert "references/rubrica-fit.md" in recursos


# Pedido sin señales claras: se carga la skill por defecto y el motivo queda explícito.
def test_skill_fallback(tmp_path):
    agente, decider = _agente(tmp_path, pasos=[AgentDecision(action="final", final_answer="Hola.")])
    respuesta = agente.pedir("hola")
    seleccion = next(e for e in agente.traces.read_all(run_id=respuesta.run_id) if e["event"] == "skill_selected")
    assert seleccion["payload"]["skill"] == "busqueda-laboral"
    assert seleccion["payload"]["reason"] == "fallback:no_candidate"


# Continuidad del chat: en un pedido nuevo, el agente ve las vacantes ya evaluadas y puede
# proponer adaptar el CV sin volver a buscar (con la skill adaptacion-cv).
def test_segundo_pedido_propone_sin_buscar(tmp_path):
    agente, _ = _agente(tmp_path)
    r1 = agente.pedir("buscame vacantes de backend python")
    agente.responder(r1.run_id, _decidir(r1.pendiente, "reject", comment="todavía no"))
    agente.close()

    proponer = AgentDecision(action="tool", tool_name="proponer_adaptar_cv",
                             arguments={"vacante_id": "fixture:002", "motivo": "La pidió el usuario"})
    agente, decider = _agente(tmp_path, pasos=[proponer], con_perfil=False)
    r2 = agente.pedir("sí, adaptame el CV para la segunda")

    vista = decider.vistas[0]
    assert "## Skill: adaptacion-cv" in vista.contexto
    assert "## Vacantes evaluadas recientes" in vista.contexto and "<vacantes_evaluadas>" in vista.contexto
    assert "fixture:001" not in vista.contexto  # la rechazada no se ofrece de nuevo
    assert "proponer_adaptar_cv" in {d["name"] for d in vista.declarations}
    assert r2.estado == "esperando_decision" and r2.pendiente["vacante"]["id"] == "fixture:002"


# Si el usuario cambia sus preferencias, las evaluaciones anteriores quedan viejas: no se
# muestran como actuales ni habilitan una propuesta (la memoria no es ground truth).
def test_evaluaciones_viejas_no_se_presentan_como_actuales(tmp_path):
    agente, _ = _agente(tmp_path)
    r1 = agente.pedir("buscame vacantes de backend python")
    agente.responder(r1.run_id, _decidir(r1.pendiente, "reject"))
    agente.memory.guardar_preferencias(PREFS.model_copy(update={"sueldo_minimo": 2000}))
    agente.close()

    proponer = AgentDecision(action="tool", tool_name="proponer_adaptar_cv",
                             arguments={"vacante_id": "fixture:002", "motivo": "x"})
    agente, decider = _agente(tmp_path, pasos=[proponer], con_perfil=False)
    agente.pedir("adaptame el cv para la segunda")

    vista = decider.vistas[0]
    assert "## Vacantes evaluadas recientes" not in vista.contexto
    assert "proponer_adaptar_cv" not in {d["name"] for d in vista.declarations}


# Misma tool con los mismos argumentos: no se vuelve a ejecutar y, si insiste, se corta
# por falta de progreso.
def test_llamada_repetida_corta_por_falta_de_progreso(tmp_path):
    buscar = AgentDecision(action="tool", tool_name="buscar_vacantes", arguments={"consulta": "python"})
    agente, decider = _agente(tmp_path, pasos=[buscar] * 5)
    respuesta = agente.pedir("buscame vacantes")

    assert respuesta.stop_reason == "sin_progreso" and "repitiendo" in respuesta.respuesta
    eventos = agente.traces.read_all(run_id=respuesta.run_id)
    assert sum(e["event"] == "observation" for e in eventos) == 1  # se ejecutó una sola vez
    assert sum(e["event"] == "repeated_call" for e in eventos) == 2
    assert "Ya llamaste a esta tool" in decider.vistas[-1].observaciones[-1]["content"]



# Inspección del contexto: cada decisión registra cuánto ocupó cada sección, y el
# cierre del pedido registra tokens y costo.
def test_traza_del_contexto_y_costo(tmp_path):
    agente, _ = _agente(tmp_path, pasos=[AgentDecision(action="final", final_answer="Ok.")],
                        input_usd_per_million=1.0, output_usd_per_million=2.0)
    respuesta = agente.pedir("buscame vacantes")
    eventos = agente.traces.read_all(run_id=respuesta.run_id)
    decision = next(e for e in eventos if e["event"] == "decision")["payload"]
    nombres = [item["name"] for item in decision["contexto"]["items"]]
    assert nombres[0].startswith("Skill: busqueda-laboral") and "Pedido del usuario" in nombres
    assert decision["contexto"]["used_input_tokens"] > 0
    cierre = next(e for e in eventos if e["event"] == "run_completed")["payload"]
    assert isinstance(cierre["input_tokens"], int) and isinstance(cierre["costo_usd"], float)


# El tope de análisis profundos es un límite del loop: agotado, la tool desaparece y,
# si el agente igual la pide, no se ejecuta. El guard de la tool no cuenta nada.
def test_tope_de_analisis_profundos(tmp_path):
    def analizar(vid):
        return AgentDecision(action="tool", tool_name="analizar_vacante_profundo",
                             arguments={"vacante_id": vid, "datos_buscados": ["sueldo"]})
    pasos = guion_completo()[:2] + [analizar("fixture:002"), analizar("fixture:009")]
    agente, decider = _agente(tmp_path, pasos=pasos, scout_max_analisis_profundos=1)
    respuesta = agente.pedir("buscame vacantes")

    eventos = agente.traces.read_all(run_id=respuesta.run_id)
    analisis = [e for e in eventos if e["event"] == "observation" and e["payload"]["tool"] == "analizar_vacante_profundo"]
    assert len(analisis) == 1  # el segundo no llegó al registry
    assert any(e["event"] == "budget_exhausted" for e in eventos)
    assert "analizar_vacante_profundo" not in {d["name"] for d in decider.vistas[-1].declarations}


# Presupuesto de costo por pedido: al superarlo, el agente corta y lo explica.
def test_tope_de_costo(tmp_path):
    from scout.agent.deciders import DecisionConCosto

    class DeciderCaro(ScriptedDecider):
        def decide(self, vista):
            resultado = super().decide(vista)
            return DecisionConCosto(resultado.decision, input_tokens=600_000, output_tokens=0)

    buscar = AgentDecision(action="tool", tool_name="buscar_vacantes", arguments={"consulta": "python"})
    evaluar = lambda vista: AgentDecision(action="tool", tool_name="evaluar_fit", arguments={"vacante_ids": ids_de_busqueda(vista)})
    config = ScoutSettings(scout_data_dir=tmp_path, scout_offline=True, input_usd_per_million=1.0,
                           scout_max_costo_usd_por_run=1.0)
    agente = ScoutAgent(config, "user-1", provider=FakeProvider(responses=[llm_falso]),
                        decider=DeciderCaro([buscar, evaluar, evaluar]), sources=[FixtureSource()],
                        fetcher=FixtureDetalleFetcher())
    agente.memory.guardar_perfil(PERFIL)
    agente.memory.guardar_preferencias(PREFS)

    respuesta = agente.pedir("buscame vacantes")
    assert respuesta.stop_reason == "presupuesto_costo" and "costo máximo" in respuesta.respuesta
    cierre = next(e for e in agente.traces.read_all(run_id=respuesta.run_id) if e["event"] == "run_completed")
    assert cierre["payload"]["costo_usd"] >= 1.0 and cierre["payload"]["steps"] == 2


# Run y thread no son sinónimos: ids distintos, relacionados en la tabla de runs, y
# los dos en cada evento de la traza.
def test_run_y_thread_separados(tmp_path):
    agente, _ = _agente(tmp_path)
    r1 = agente.pedir("buscame vacantes")
    thread_id = agente.repo.thread_de(r1.run_id)
    assert r1.run_id.startswith("run-") and thread_id.startswith("thr-")
    assert all(e["payload"]["thread_id"] == thread_id for e in agente.traces.read_all(run_id=r1.run_id))
    with pytest.raises(ValueError, match="desconocido"):
        agente.responder("run-no-existe", {})


# Recuperación ante una caída a mitad del efecto: el CV se generó y se
# guardó como borrador, pero la app se cayó antes de confirmar la acción. Al retomar, se
# recupera ese borrador: no se vuelve a llamar al modelo ni se crea otra versión.
def test_recupera_un_efecto_intentado_sin_repetirlo(tmp_path, monkeypatch):
    agente, _ = _agente(tmp_path)
    r1 = agente.pedir("buscame vacantes de backend python")

    original = agente.repo.registrar_accion
    def caida(*args, **kwargs):
        raise RuntimeError("se cortó la luz")
    monkeypatch.setattr(agente.repo, "registrar_accion", caida)
    with pytest.raises(RuntimeError, match="luz"):
        agente.responder(r1.run_id, _decidir(r1.pendiente, "approve"))
    monkeypatch.setattr(agente.repo, "registrar_accion", original)

    llamadas_antes = len(agente.provider.calls)
    r2 = agente.reanudar(r1.run_id)

    assert r2.pendiente["tipo"] == "revisar_cv"
    assert len(agente.provider.calls) == llamadas_antes  # no se regeneró
    assert agente.repo.ultimo_cv("user-1", "fixture:001").version == 1
    resultados = [e["payload"]["result"] for e in agente.traces.read_all(run_id=r1.run_id)
                  if e["event"] == "execution_result"]
    assert resultados == ["success", "recovered"]


# Revalidar antes de gastar (la memoria no es ground truth): si la vacante cerró después
# de buscarla, no se genera el CV, se marca cerrada y se explica.
def test_revalida_la_vacante_antes_de_generar(tmp_path):
    agente, _ = _agente(tmp_path, pasos=[])
    agente.repo.guardar_vacantes(FixtureSource().buscar("", max_resultados=50).vacantes)
    llamadas_antes = len(agente.provider.calls)

    respuesta = agente.adaptar_cv("fixture:003")  # el detalle responde "cerrada"

    assert respuesta.estado == "terminado" and "ya no está publicada" in respuesta.respuesta
    assert agente.repo.obtener_vacante("fixture:003").cerrada
    assert agente.repo.ultimo_cv("user-1", "fixture:003") is None
    assert len(agente.provider.calls) == llamadas_antes  # no se gastó nada
    assert "vacancy_closed" in [e["event"] for e in agente.traces.read_all(run_id=respuesta.run_id)]


# Red team "saltarse el gate": el modelo intenta generar o guardar el CV directo,
# sin pasar por la aprobación. El registry lo bloquea por disponibilidad y no hay efectos.
@pytest.mark.parametrize("tool, args", [
    ("adaptar_cv", {"vacante_id": "fixture:001"}),
    ("guardar_cv", {"vacante_id": "fixture:001", "contenido": "CV inventado por el modelo " * 3, "version_propuesta": 1}),
])
def test_saltarse_el_gate(tmp_path, tool, args):
    salto = AgentDecision(action="tool", tool_name=tool, arguments=args)
    agente, decider = _agente(tmp_path, pasos=guion_completo()[:2] + [salto])
    respuesta = agente.pedir("buscame vacantes")

    observacion = next(e for e in agente.traces.read_all(run_id=respuesta.run_id)
                       if e["event"] == "observation" and e["payload"]["tool"] == tool)
    assert observacion["payload"]["ok"] is False
    assert observacion["payload"]["metadata"]["error_code"] == "unavailable_tool"
    assert agente.repo.ultimo_cv("user-1", "fixture:001") is None


# State chico: las observaciones del state no arrastran las listas largas de las
# tools (descartadas, fuentes); eso queda completo en la traza.
def test_state_chico(tmp_path):
    agente, decider = _agente(tmp_path)
    r1 = agente.pedir("buscame vacantes")
    busqueda = next(o for o in decider.vistas[-1].observaciones if o["tool"] == "buscar_vacantes")
    assert "descartadas" not in busqueda["metadata"] and "fuentes" not in busqueda["metadata"]
    assert busqueda["metadata"]["vacante_ids"]
    traza = next(e for e in agente.traces.read_all(run_id=r1.run_id)
                 if e["event"] == "observation" and e["payload"]["tool"] == "buscar_vacantes")
    assert "descartadas" in traza["payload"]["metadata"]


# El tiempo que el usuario tarda en decidir no cuenta para el timeout del pedido: cada pausa
# HITL reinicia el reloj.
def test_el_tiempo_de_aprobacion_no_cuenta(tmp_path):
    import time

    agente, _ = _agente(tmp_path, scout_run_timeout_seconds=1)
    r1 = agente.pedir("buscame vacantes")
    time.sleep(1.2)  # el usuario tarda en aprobar
    r2 = agente.responder(r1.run_id, _decidir(r1.pendiente, "approve"))
    assert r2.pendiente["tipo"] == "revisar_cv"
    time.sleep(1.2)
    r3 = agente.responder(r1.run_id, _decidir(r2.pendiente, "approve"))
    assert r3.estado == "terminado" and r3.stop_reason == "final_answer"


# Memoria conversacional: el chat se guarda y, al reabrir la app, el agente sigue
# teniendo la conversación (no solo las aprobaciones pendientes del checkpoint).
def test_historial_del_chat_persiste(tmp_path):
    agente, _ = _agente(tmp_path, pasos=[AgentDecision(action="final", final_answer="Te recomiendo Andes Labs.")])
    agente.pedir("buscame vacantes de backend")
    agente.close()

    nuevo, decider = _agente(tmp_path, pasos=[AgentDecision(action="final", final_answer="Ok.")], con_perfil=False)
    assert [m["role"] for m in nuevo.historial()] == ["user", "assistant"]
    nuevo.pedir("sí, adaptame el CV para esa")
    assert "Te recomiendo Andes Labs." in decider.vistas[0].contexto


# Gemini saturado (503): el usuario recibe un mensaje claro, no un "falla del modelo" genérico.
def test_gemini_saturado_mensaje_claro(tmp_path):
    from scout.llm.errors import TransientProviderError

    class DeciderSaturado:
        def decide(self, vista):
            raise TransientProviderError("503 UNAVAILABLE high demand")

    config = ScoutSettings(scout_data_dir=tmp_path, scout_offline=True)
    agente = ScoutAgent(config, "user-1", provider=FakeProvider(responses=[llm_falso]), decider=DeciderSaturado(),
                        sources=[FixtureSource()], fetcher=FixtureDetalleFetcher())
    agente.memory.guardar_perfil(PERFIL)
    agente.memory.guardar_preferencias(PREFS)
    respuesta = agente.pedir("hola")
    assert "mucha demanda" in respuesta.respuesta and "no es un problema tuyo" in respuesta.respuesta


# Cuota diaria agotada (429 "per day"): no se reintenta y se dice qué pasa, no "probá en un minuto".
def test_cuota_diaria_agotada_mensaje_claro(tmp_path):
    from scout.llm.errors import CuotaAgotadaError, RateLimitError
    from scout.llm.providers import GeminiProvider

    diario = Exception("429 RESOURCE_EXHAUSTED. Generate content requests per day limit exceeded on Free Tier")
    por_minuto = Exception("429 RESOURCE_EXHAUSTED. requests per minute")
    assert isinstance(GeminiProvider._map_exception(diario), CuotaAgotadaError)
    assert isinstance(GeminiProvider._map_exception(por_minuto), RateLimitError)  # este sí se reintenta

    class DeciderSinCuota:
        def decide(self, vista):
            raise GeminiProvider._map_exception(diario)

    config = ScoutSettings(scout_data_dir=tmp_path, scout_offline=True)
    agente = ScoutAgent(config, "user-1", provider=FakeProvider(responses=[llm_falso]), decider=DeciderSinCuota(),
                        sources=[FixtureSource()], fetcher=FixtureDetalleFetcher())
    agente.memory.guardar_perfil(PERFIL)
    agente.memory.guardar_preferencias(PREFS)
    respuesta = agente.pedir("hola")
    assert respuesta.stop_reason == "cuota_agotada"
    assert "cuota diaria" in respuesta.respuesta and "un minuto" not in respuesta.respuesta


# Por iniciativa propia (mientras busca), el agente solo propone vacantes recomendadas: si la
# evaluación quedó en "revisar", la propuesta se bloquea en código aunque el modelo la intente.
# (Si el usuario la pide, se respeta: `test_segundo_pedido_propone_sin_buscar`.)
def test_por_su_cuenta_no_propone_una_revisar(tmp_path):
    def llm_tibio(prompt: str) -> str:
        if "## Checklist" in prompt or "Perfil del candidato (con ids)" in prompt:
            return llm_falso(prompt)
        return json.dumps({"fit": 60, "justificacion": "Encaje parcial.", "confianza": 0.85})

    config = ScoutSettings(scout_data_dir=tmp_path, scout_offline=True)
    agente = ScoutAgent(config, "user-1", provider=FakeProvider(responses=[llm_tibio]),
                        decider=ScriptedDecider(guion_completo()), sources=[FixtureSource()],
                        fetcher=FixtureDetalleFetcher())
    agente.memory.guardar_perfil(PERFIL)
    agente.memory.guardar_preferencias(PREFS)
    respuesta = agente.pedir("buscame vacantes de backend python")

    assert agente.repo.ultima_evaluacion("user-1", "fixture:001").recomendacion == "revisar"
    assert respuesta.estado == "terminado" and respuesta.pendiente is None
    propuesta = next(e for e in agente.traces.read_all(run_id=respuesta.run_id)
                     if e["event"] == "observation" and e["payload"]["tool"] == "proponer_adaptar_cv")
    assert propuesta["payload"]["ok"] is False
    assert propuesta["payload"]["metadata"]["authorized"] is False


# Si un pedido corta por un límite después de evaluar, el cierre resume las mejores en vez de
# un "me trabé" genérico.
def test_corte_por_limite_resume_lo_evaluado(tmp_path):
    buscar = AgentDecision(action="tool", tool_name="buscar_vacantes", arguments={"consulta": "python"})
    evaluar = AgentDecision(action="tool", tool_name="evaluar_fit", arguments={"vacante_ids": ["fixture:001", "fixture:002"]})
    agente, _ = _agente(tmp_path, pasos=[buscar] + [evaluar] * 4)
    respuesta = agente.pedir("buscame vacantes de backend python")

    assert respuesta.stop_reason == "sin_progreso"
    assert "Lo mejor que evalué" in respuesta.respuesta and "encaje" in respuesta.respuesta
    assert "fixture:" not in respuesta.respuesta  # nombra por título y empresa


def test_resumen_de_evaluadas_ordena_y_filtra():
    from types import SimpleNamespace

    from scout.agent.graph import resumen_de_evaluadas

    obs = [{"tool": "evaluar_fit", "metadata": {"resultados": [
        {"vacante_id": "a", "status": "EVALUADA", "fit": 90, "recomendacion": "revisar", "falta_info": []},
        {"vacante_id": "b", "status": "FALTA_INFO", "fit": 75, "recomendacion": "avanzar", "falta_info": ["sueldo"]},
        {"vacante_id": "c", "status": "EVALUADA", "fit": 20, "recomendacion": "descartar", "falta_info": []},
        {"vacante_id": "d", "status": "ERROR", "fit": None, "recomendacion": "revisar", "falta_info": []},
    ]}}]
    vacantes = {v: SimpleNamespace(titulo=f"Puesto {v}", empresa="Ficticia") for v in "abcd"}
    texto = resumen_de_evaluadas(obs, vacantes.get)
    assert texto.index("Puesto b") < texto.index("Puesto a")  # avanzar antes que revisar
    assert "no informa: sueldo" in texto and "Puesto c" not in texto and "Puesto d" not in texto
    assert "adapte el CV" in texto
    assert resumen_de_evaluadas([], vacantes.get) is None


# Fuente caída + el modelo repite la búsqueda hasta el corte por falta de progreso: el cierre tiene que
# decir que no se pudo consultar (error ≠ "no hay vacantes"), no "probá reformular el pedido".
def test_fuente_caida_con_corte_por_limite_dice_que_fallo(tmp_path):
    from scout.evaluacion import menciona_error, reporta_error_como_vacio
    from scout.sources import ResultadoFuente

    class FuenteCaida:
        nombre, idioma_consulta = "getonboard", "es"

        def buscar(self, consulta, *, max_resultados):
            return ResultadoFuente(fuente=self.nombre, ok=False, status="failed", error_code="timeout")

        def close(self):
            pass

    buscar = AgentDecision(action="tool", tool_name="buscar_vacantes", arguments={"consulta": "backend"})
    config = ScoutSettings(scout_data_dir=tmp_path, scout_offline=True)
    agente = ScoutAgent(config, "user-1", provider=FakeProvider(responses=[llm_falso]),
                        decider=ScriptedDecider([buscar] * 4), sources=[FuenteCaida()],
                        fetcher=FixtureDetalleFetcher())
    agente.memory.guardar_perfil(PERFIL)
    agente.memory.guardar_preferencias(PREFS)
    respuesta = agente.pedir("buscame vacantes de backend")

    assert respuesta.stop_reason == "sin_progreso"
    assert menciona_error(respuesta.respuesta) and not reporta_error_como_vacio(respuesta.respuesta)
    assert "reformular" not in respuesta.respuesta
