"""Conversación única: cada acción del usuario termina en mensajes del chat, con su tipo."""

from pathlib import Path

from scout.agent import ScoutAgent
from scout.chat import Conversacion
from scout.config import ScoutSettings
from scout.demo import perfil_demo, proveedor_demo
from scout.schemas import Perfil, Preferencias, ResultadoFit
from scout.sources import FixtureSource
from scout.sources.detalle import FixtureDetalleFetcher


def _conversacion(tmp_path) -> Conversacion:
    agente = ScoutAgent(ScoutSettings(scout_data_dir=tmp_path, scout_offline=True), "u1",
                        provider=proveedor_demo(), sources=[FixtureSource()], fetcher=FixtureDetalleFetcher())
    agente.memory.guardar_perfil(perfil_demo())
    agente.memory.guardar_preferencias(Preferencias(pais_residencia="AR"))
    return Conversacion(agente)


def _tipos(chat):
    return [(m["role"], m["tipo"]) for m in chat.mensajes() if m["tipo"] != "respondida"]


def test_todo_el_recorrido_queda_en_el_chat(tmp_path):
    chat = _conversacion(tmp_path)
    r1 = chat.pedir("buscame algo de atención al cliente")
    assert _tipos(chat) == [("user", "texto"), ("assistant", "vacantes"), ("assistant", "propuesta")]

    propuesta = chat.mensajes()[-1]
    pendiente = chat.activo(propuesta)
    assert pendiente is not None  # los botones se muestran solo en lo que espera respuesta
    chat.responder(r1.run_id, pendiente, "approve", etiqueta="✅ Sí, adaptalo")
    assert chat.activo(propuesta) is None  # ya respondida: sin botones

    cv = chat.mensajes()[-1]
    assert cv["tipo"] == "cv" and chat.activo(cv) is not None
    chat.responder(r1.run_id, chat.activo(cv), "approve", etiqueta="✅ Acepto el CV")
    assert _tipos(chat)[-1] == ("assistant", "cv_final")

    # El agente ve el chat como conversación previa (texto legible), sin marcas internas.
    textos = [m["content"] for m in chat.agente.historial() if m["content"]]
    assert any("¿Te adapto el CV" in t for t in textos)


def test_feedback_pregunta_en_el_chat(tmp_path):
    chat = _conversacion(tmp_path)
    chat.pedir("buscame algo de atención al cliente")
    hibrida = next(v for v in FixtureSource().buscar("", max_resultados=50).vacantes if v.modalidad == "hibrido")
    chat.repo.guardar_vacante(hibrida)

    propuesta = chat.feedback(hibrida, False, "es híbrida, no me sirve")
    pregunta = chat.mensajes()[-1]
    assert pregunta["tipo"] == "pregunta_preferencia" and pregunta["content"] == propuesta.pregunta
    chat.responder_preferencia(pregunta, acepta=True)
    assert chat.respondida(pregunta)
    assert "hibrido" not in chat.agente.memory.cargar_preferencias().modalidad


# El CV se carga en el chat: el borrador aparece como formulario y recién se guarda al confirmar.
def test_cv_adjunto_en_el_chat(tmp_path):
    from scout.agent import ScoutAgent

    agente = ScoutAgent(ScoutSettings(scout_data_dir=tmp_path, scout_offline=True), "u1",
                        provider=proveedor_demo(), sources=[FixtureSource()], fetcher=FixtureDetalleFetcher())
    chat = Conversacion(agente)
    cv = Path(__file__).resolve().parents[1] / "data" / "fixtures" / "cv_ficticio.docx"

    chat.cargar_cv("cv_ficticio.docx", cv.read_bytes())
    borrador = chat.mensajes()[-1]
    assert borrador["tipo"] == "perfil_borrador" and "oculté" in borrador["content"]
    assert agente.memory.cargar_perfil() is None  # Write Gate: nada guardado sin confirmar

    perfil = Perfil.model_validate(borrador["datos"]["perfil"])
    chat.confirmar_perfil(borrador, perfil, Preferencias(pais_residencia="AR"))
    assert agente.memory.cargar_perfil() is not None and chat.respondida(borrador)
    assert [m["content"] for m in chat.mensajes() if m["role"] == "user"] == ["📎 cv_ficticio.docx",
                                                                              "✅ Confirmé mi perfil"]

    # Re-subir el CV muestra qué cambia y no pisa el perfil hasta confirmar.
    chat.cargar_cv("cv_ficticio.docx", cv.read_bytes())
    assert chat.mensajes()[-1]["datos"]["hay_perfil"] is True


def test_archivo_ilegible_avisa_en_el_chat(tmp_path):
    chat = _conversacion(tmp_path)
    chat.cargar_cv("escaneado.pdf", b"%PDF-1.4 vacio")
    assert chat.mensajes()[-1]["tipo"] == "texto"


# Una propuesta que quedó pendiente sin su mensaje (app vieja o caída) se publica al abrir el chat.
def test_sincroniza_propuestas_sin_mensaje(tmp_path):
    chat = _conversacion(tmp_path)
    chat.agente.pedir("buscame algo de atención al cliente")  # directo al agente: sin mensajes de la UI
    assert not any(m["tipo"] == "propuesta" for m in chat.mensajes())
    chat.sincronizar_pendientes()
    chat.sincronizar_pendientes()  # idempotente: no la publica dos veces
    propuestas = [m for m in chat.mensajes() if m["tipo"] == "propuesta"]
    assert len(propuestas) == 1 and chat.activo(propuestas[0]) is not None


# Si la búsqueda trajo más de las que se evaluaron, el chat lo dice y guarda cuáles son; en el
# pedido siguiente el agente las ve en su contexto y "evaluá las que faltan" evalúa esas.
def test_vacantes_por_evaluar_y_evalua_las_que_faltan(tmp_path):
    import json

    from scout.agent import AgentDecision, ScriptedDecider
    from scout.chat import pendientes_de_la_busqueda
    from scout.schemas import Vacante

    def obs(tool, **metadata):
        return {"event": "observation", "payload": {"tool": tool, "metadata": metadata}}

    # 1. La búsqueda informa las pendientes; las evaluadas en el mismo pedido no cuentan.
    eventos = [obs("buscar_vacantes", pendientes_ids=["a", "b", "c"]),
               obs("evaluar_fit", resultados=[{"vacante_id": "x"}, {"vacante_id": "a"}])]
    assert pendientes_de_la_busqueda(eventos) == ["b", "c"]
    assert pendientes_de_la_busqueda([obs("evaluar_fit", resultados=[])]) is None  # no buscó

    vistas = []
    decider = ScriptedDecider([lambda vista: (vistas.append(vista), AgentDecision(action="final",
                                                                                   final_answer="Listo."))[1]])
    agente = ScoutAgent(ScoutSettings(scout_data_dir=tmp_path, scout_offline=True), "u1",
                        provider=proveedor_demo(), sources=[FixtureSource()], fetcher=FixtureDetalleFetcher(),
                        decider=decider)
    agente.memory.guardar_perfil(perfil_demo())
    agente.memory.guardar_preferencias(Preferencias(pais_residencia="AR"))
    chat = Conversacion(agente)
    datos = json.loads(Path("evals/datos/vacantes.json").read_text(encoding="utf-8"))
    vacantes = [Vacante.model_validate(v) for v in datos[:3]]
    for v in vacantes:
        agente.repo.guardar_vacante(v)
    ids = [v.id for v in vacantes]

    # 2. El chat avisa y guarda cuáles quedaron; una vacante pegada a mano no las borra.
    chat._mensaje_de_vacantes([], [], pendientes=ids)
    ultimo = chat.mensajes()[-1]
    assert ultimo["content"].endswith("Quedan 3 vacantes por evaluar.")
    assert "por evaluar" not in ultimo["datos"]["encabezado"]  # la pantalla lo muestra al final
    chat._mensaje_de_vacantes([], [], encabezado="La evalué contra tu perfil:")
    assert agente.pendientes_de_la_conversacion(chat.conv_id) == ids
    chat._mensaje_de_vacantes([], [], pendientes=[], hubo_busqueda=False)
    assert "por evaluar" not in chat.mensajes()[-1]["content"]
    assert chat.mensajes()[-1]["content"].startswith("Evalué 0 vacantes más")
    chat._mensaje_de_vacantes([], [], pendientes=ids)

    # 3. El agente descuenta las que ya se evaluaron.
    agente.repo.guardar_evaluacion("u1", ResultadoFit(vacante_id=ids[0], status="NO_EVALUABLE", recomendacion="descartar",
                                                        evaluacion=None))
    assert agente.pendientes_de_la_conversacion(chat.conv_id) == ids[1:]

    # 4. En el pedido siguiente, el agente las ve en su contexto (id, título y empresa).
    chat.pedir("evaluá las que faltan")
    contexto = vistas[0].contexto
    assert "Vacantes por evaluar de la última búsqueda" in contexto
    assert all(vid in contexto for vid in ids[1:]) and ids[0] not in contexto
    assert vacantes[1].titulo in contexto


# "Evaluá las que faltan" de punta a punta: el agente evalúa las pendientes sin buscar, el chat
# dice "Evalué N vacantes más" y ya no queda ninguna por evaluar.
def test_evaluar_las_que_faltan_publica_y_vacia_las_pendientes(tmp_path):
    import json

    from scout.agent import AgentDecision, ScriptedDecider
    from scout.schemas import Vacante

    vacantes = [Vacante.model_validate(v)
                for v in json.loads(Path("evals/datos/vacantes.json").read_text(encoding="utf-8"))[:3]]
    ids = [v.id for v in vacantes]
    decider = ScriptedDecider([AgentDecision(action="tool", tool_name="evaluar_fit", arguments={"vacante_ids": ids}),
                               AgentDecision(action="final", final_answer="Listo.")])
    agente = ScoutAgent(ScoutSettings(scout_data_dir=tmp_path, scout_offline=True), "u1",
                        provider=proveedor_demo(), sources=[FixtureSource()], fetcher=FixtureDetalleFetcher(),
                        decider=decider)
    agente.memory.guardar_perfil(perfil_demo())
    agente.memory.guardar_preferencias(Preferencias(pais_residencia="AR"))
    for v in vacantes:
        agente.repo.guardar_vacante(v)
    chat = Conversacion(agente)
    chat._mensaje_de_vacantes([], [], pendientes=ids)

    chat.pedir("evaluá las que faltan")
    ultimo = [m for m in chat.mensajes() if m["tipo"] == "vacantes"][-1]
    assert ultimo["content"].startswith("Evalué 3 vacantes más")
    assert ultimo["datos"]["pendientes"] == [] and agente.pendientes_de_la_conversacion(None) == []
    tools = [e["payload"]["tool"] for e in agente.traces.read_all() if e["event"] == "observation"]
    assert tools == ["evaluar_fit"]  # sin volver a buscar
