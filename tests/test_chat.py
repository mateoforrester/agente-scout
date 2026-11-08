"""Conversación única: cada acción del usuario termina en mensajes del chat, con su tipo."""

from pathlib import Path

from scout.agent import ScoutAgent
from scout.chat import Conversacion
from scout.config import ScoutSettings
from scout.demo import perfil_demo, proveedor_demo
from scout.schemas import Perfil, Preferencias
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
