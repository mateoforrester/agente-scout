"""Propuestas con botones: el modelo decide qué responder, pero si hay una vacante "avanzar" y no
la propuso (respondió en texto), la propone el código, así siempre aparece la aprobación.

Caso real: con una propuesta sin responder, el usuario pidió "evaluame el resto"; aparecieron
vacantes mejores y el modelo las recomendó en texto, sin botones.
"""

from datetime import datetime, timedelta, timezone

from scout import inspeccion
from scout.agent import AgentDecision, ScoutAgent, ScriptedDecider
from scout.agent.graph import vacante_para_proponer
from scout.chat import Conversacion
from scout.config import ScoutSettings
from scout.demo import perfil_demo, proveedor_demo
from scout.schemas import Preferencias, Vacante
from scout.sources import ResultadoFuente
from scout.sources.detalle import FixtureDetalleFetcher


def _evaluacion(*resultados):
    return {"tool": "evaluar_fit", "ok": True, "content": "", "metadata": {"resultados": [
        {"vacante_id": vid, "fit": fit, "recomendacion": rec, "status": "EVALUADA"} for vid, fit, rec in resultados]}}


EVALUADAS = _evaluacion(("a", 76, "avanzar"), ("b", 88, "avanzar"), ("c", 92, "revisar"))


def test_propone_la_mejor_avanzar_si_no_hay_ninguna_abierta():
    assert vacante_para_proponer([EVALUADAS], [], "buscame algo") == {"vacante_id": "b", "fit": 88}
    # Sin ninguna "avanzar" (la de 92 quedó "revisar") o sin evaluar nada: no se propone.
    assert vacante_para_proponer([_evaluacion(("c", 92, "revisar"))], [], "buscame algo") is None
    assert vacante_para_proponer([], [], "hola") is None


def test_con_una_propuesta_abierta_solo_propone_si_aparece_una_mejor():
    abierta_75 = [{"vacante_id": "x", "fit": 75}]
    assert vacante_para_proponer([EVALUADAS], abierta_75, "evaluame el resto") == {"vacante_id": "b", "fit": 88}
    assert vacante_para_proponer([EVALUADAS], [{"vacante_id": "x", "fit": 88}], "evaluame el resto") is None
    assert vacante_para_proponer([EVALUADAS], [{"vacante_id": "x", "fit": 90}], "evaluame el resto") is None
    # Nunca la misma vacante que ya está esperando: pasa a la siguiente mejor (si supera a la abierta).
    assert vacante_para_proponer([EVALUADAS], [{"vacante_id": "b", "fit": 70}], "otra vez") == \
        {"vacante_id": "a", "fit": 76}


def test_respeta_al_usuario_y_no_insiste_en_el_mismo_pedido():
    for pedido in ("evaluá las que faltan pero no me propongas nada", "solo evaluá las vacantes",
                   "buscame vacantes sin proponer adaptar el CV", "solamente buscá, no adaptes nada"):
        assert vacante_para_proponer([EVALUADAS], [], pedido) is None, pedido
    # Si en este pedido ya hubo un intento de proponer (aunque lo haya frenado una regla), no se repite.
    intento = {"tool": "proponer_adaptar_cv", "ok": False, "content": "", "metadata": {}}
    assert vacante_para_proponer([EVALUADAS, intento], [], "buscame algo") is None


# ---- de punta a punta -------------------------------------------------------------------------

class _Fuente:
    """Devuelve las vacantes que el test le cargue antes de cada pedido."""
    nombre, idioma_consulta = "getonboard", "es"

    def __init__(self):
        self.vacantes = []

    def buscar(self, consulta, *, max_resultados):
        return ResultadoFuente(fuente=self.nombre, ok=True, status="success", vacantes=self.vacantes)

    def close(self):
        pass


def _vacante(clave: str, empresa: str, habilidades: str) -> Vacante:
    # En la demo, el encaje sube con cada habilidad del perfil que aparece en la vacante (3 → 76, 4 → 88).
    return Vacante(id=f"getonboard:{clave}", fuente="getonboard", url=f"https://example.com/{clave}",
                   titulo="Representante de Atención al Cliente", empresa=empresa, modalidad="remoto",
                   paises_elegibles=["AR"], sueldo_min=900000, sueldo_max=1100000, moneda="ARS", seniority="junior",
                   descripcion=f"Atención al cliente remota desde Argentina. Requisitos: {habilidades}.",
                   publicada_en=datetime.now(timezone.utc) - timedelta(hours=2))


def _buscar(vista):
    return AgentDecision(action="tool", tool_name="buscar_vacantes", arguments={"consulta": "atención al cliente"})


def _evaluar(vista):
    ids = [o for o in vista.observaciones if o["tool"] == "buscar_vacantes"][-1]["metadata"]["vacante_ids"]
    return AgentDecision(action="tool", tool_name="evaluar_fit", arguments={"vacante_ids": ids})


def _recomendar_en_texto(vista):
    return AgentDecision(action="final", final_answer="Te recomiendo la mejor. ¿Querés que adapte tu CV?")


def test_tres_pedidos_seguidos_y_una_aprobacion_tardia(tmp_path):
    fuente = _Fuente()
    decider = ScriptedDecider([_buscar, _evaluar, _recomendar_en_texto] * 3)
    agente = ScoutAgent(ScoutSettings(scout_data_dir=tmp_path, scout_offline=True), "u1",
                        provider=proveedor_demo(), decider=decider, sources=[fuente], fetcher=FixtureDetalleFetcher())
    agente.memory.guardar_perfil(perfil_demo())
    agente.memory.guardar_preferencias(Preferencias(pais_residencia="AR"))
    chat = Conversacion(agente, agente.repo.crear_conversacion("u1"))

    # 1. El modelo recomienda en texto: el código propone la mejor, con botones.
    fuente.vacantes = [_vacante("norte", "Norte Servicios", "chat y mail, CRM y buena redacción")]
    primera = chat.pedir("buscame vacantes de atención al cliente")
    assert primera.pendiente and primera.pendiente["vacante"]["empresa"] == "Norte Servicios"
    assert chat.mensajes()[-1]["tipo"] == "propuesta"
    eventos = agente.traces.read_all(run_id=primera.run_id)
    assert any(e["event"] == "propuesta_automatica" for e in eventos)
    fila = next(f for f in inspeccion.traza_legible(eventos) if f["evento"] == "propuesta_automatica")
    assert fila["actor"] == "código" and "76%" in fila["detalle"]
    assert {"quien": "código", "que": "propuso la mejor recomendada"} in inspeccion.decidido_por(eventos)

    # 2. Sin responder la primera, aparece una mejor (88 > 76): se propone y avisa que la otra sigue.
    fuente.vacantes = [_vacante("sur", "Sur Contact", "atención telefónica, chat y mail, CRM y buena redacción")]
    segunda = chat.pedir("buscame otra")
    assert segunda.pendiente and segunda.pendiente["vacante"]["empresa"] == "Sur Contact"
    propuesta = chat.mensajes()[-1]
    assert propuesta["tipo"] == "propuesta" and "Sur Contact" in propuesta["content"]
    assert "La propuesta anterior (**Representante de Atención al Cliente · Norte Servicios**, 76%) sigue " \
           "esperando tu decisión más arriba: podés responder la que prefieras." in propuesta["content"]

    # 3. Una que no supera a las abiertas: no se apila otra propuesta; se avisa que hay dos esperando.
    fuente.vacantes = [_vacante("este", "Este Atención", "chat y mail, CRM y buena redacción")]
    tercera = chat.pedir("buscame una más")
    assert tercera.pendiente is None
    assert chat.mensajes()[-1]["content"] == "2 propuestas anteriores siguen esperando tu decisión más arriba."
    assert len(agente.pendientes(conversacion_id=chat.conv_id)) == 2

    # 4. La primera, aprobada después de todo eso, sigue funcionando: genera el CV para revisar.
    pendiente = agente.pendiente(primera.run_id)
    despues = chat.responder(primera.run_id, pendiente, "approve", etiqueta="✅ Sí, adaptalo")
    assert despues.pendiente and despues.pendiente["tipo"] == "revisar_cv"
    assert despues.pendiente["accion"]["args"]["vacante_id"] == "getonboard:norte"
    agente.close()


def test_si_el_usuario_pide_no_proponer_no_aparecen_botones(tmp_path):
    fuente = _Fuente()
    fuente.vacantes = [_vacante("norte", "Norte Servicios", "chat y mail, CRM y buena redacción")]
    agente = ScoutAgent(ScoutSettings(scout_data_dir=tmp_path, scout_offline=True), "u1",
                        provider=proveedor_demo(), decider=ScriptedDecider([_buscar, _evaluar, _recomendar_en_texto]),
                        sources=[fuente], fetcher=FixtureDetalleFetcher())
    agente.memory.guardar_perfil(perfil_demo())
    agente.memory.guardar_preferencias(Preferencias(pais_residencia="AR"))
    respuesta = Conversacion(agente).pedir("buscame vacantes de atención al cliente, solo evaluá sin proponer")
    assert respuesta.pendiente is None
    assert not any(e["event"] == "propuesta_automatica" for e in agente.traces.read_all())
    agente.close()


def test_el_aviso_en_vivo_cuenta_solo_las_que_evalua_de_verdad(tmp_path):
    from scout.agent.progreso import mensaje_de_tool

    diez = {"vacante_ids": [f"v{i}" for i in range(10)]}
    assert mensaje_de_tool("evaluar_fit", diez) == "Evaluando 10 vacantes contra tu perfil"
    assert mensaje_de_tool("evaluar_fit", diez, reutilizadas=8) == "Evaluando 2 vacantes nuevas (8 ya estaban evaluadas)"
    assert mensaje_de_tool("evaluar_fit", diez, reutilizadas=9) == "Evaluando 1 vacante nueva (9 ya estaban evaluadas)"
    assert mensaje_de_tool("evaluar_fit", diez, reutilizadas=10) == \
        "Revisando 10 vacantes que ya habías evaluado (no hace falta evaluarlas de nuevo)"
    assert mensaje_de_tool("evaluar_fit", {"vacante_ids": ["v"]}, reutilizadas=1) == \
        "Revisando la vacante que ya habías evaluado (no hace falta evaluarla de nuevo)"

    # De punta a punta: la misma búsqueda dos veces; la segunda no evalúa nada nuevo y lo dice.
    fuente = _Fuente()
    fuente.vacantes = [_vacante("norte", "Norte Servicios", "chat y mail, CRM y buena redacción"),
                       _vacante("sur", "Sur Contact", "atención telefónica, chat y mail, CRM y buena redacción")]
    agente = ScoutAgent(ScoutSettings(scout_data_dir=tmp_path, scout_offline=True), "u1", provider=proveedor_demo(),
                        decider=ScriptedDecider([_buscar, _evaluar, _recomendar_en_texto] * 2),
                        sources=[fuente], fetcher=FixtureDetalleFetcher())
    agente.memory.guardar_perfil(perfil_demo())
    agente.memory.guardar_preferencias(Preferencias(pais_residencia="AR"))
    avisos = []

    def al_progresar(evento):
        if evento.get("tipo") == "progreso" and evento.get("etapa") == "tool":
            avisos.append(evento["mensaje"])

    chat = Conversacion(agente)
    chat.pedir("buscame atención al cliente, solo evaluá", al_progresar=al_progresar)
    chat.pedir("buscame atención al cliente otra vez, solo evaluá", al_progresar=al_progresar)
    evaluando = [a for a in avisos if "evalu" in a.lower()]
    assert evaluando == ["Evaluando 2 vacantes contra tu perfil",
                         "Revisando 2 vacantes que ya habías evaluado (no hace falta evaluarlas de nuevo)"]
    agente.close()
