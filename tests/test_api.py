"""La API de Scout (C14): contrato HTTP, HITL por HTTP, eventos y "dos clientes, un agente".

Como las Comprobaciones 4-6 del notebook de la Clase 14: se prueba con `TestClient`, sin
levantar un servidor ni usar la red, en modo demo y con los datos en una carpeta temporal.
"""

import json
from pathlib import Path

from fastapi.testclient import TestClient
import pytest

from scout import api
from scout.agent import ScoutAgent
from scout.app_factory import AgenteArmado
from scout.chat import Conversacion
from scout.config import ScoutSettings
from scout.demo import perfil_demo, proveedor_demo
from scout.schemas import Preferencias
from scout.servicio import ScoutService
from scout.sources import FixtureSource
from scout.sources.detalle import FixtureDetalleFetcher


def _servicio(tmp_path, *, con_perfil=True) -> ScoutService:
    agente = ScoutAgent(ScoutSettings(scout_data_dir=tmp_path, scout_offline=True), "local",
                        provider=proveedor_demo(), sources=[FixtureSource()], fetcher=FixtureDetalleFetcher())
    if con_perfil:
        agente.memory.guardar_perfil(perfil_demo())
        agente.memory.guardar_preferencias(Preferencias(pais_residencia="AR"))
    return ScoutService(armado=AgenteArmado(agente, modo_vivo=False, vacantes_reales=False))


@pytest.fixture
def cliente(tmp_path):
    servicio = _servicio(tmp_path)
    api.usar_servicio(servicio)
    with TestClient(api.app) as client:
        yield client, servicio
    api.usar_servicio(None)


def _decision(run: dict, decision: str, **extra) -> dict:
    p = run["pendiente"]
    return {"decision": decision, "action_id": p["action_id"], "proposal_version": p["version"],
            "args_hash": p["args_hash"], **extra}


def test_salud_y_arquitectura(cliente):
    client, _ = cliente
    assert client.get("/health/live").json() == {"status": "ok"}
    listo = client.get("/health/ready").json()
    assert listo["status"] == "ready" and listo["modo"] == "demo"
    assert set(listo["skills"]) == {"busqueda-laboral", "adaptacion-cv"}
    arq = client.get("/arquitectura").json()
    assert {"preparar", "decidir", "aprobar_intencion", "revisar_cv"} <= set(arq["nodos"])
    assert arq["checkpointer"] == "SqliteSaver"


# Errores que también son parte del contrato (C14 p13): 422, 404 y 409.
def test_errores_del_contrato(cliente):
    client, _ = cliente
    conv = client.post("/conversaciones").json()["conv_id"]
    assert client.post(f"/conversaciones/{conv}/pedidos", json={"texto": ""}).status_code == 422
    assert client.post("/conversaciones/no-existe/pedidos", json={"texto": "hola"}).status_code == 404
    assert client.get("/runs/run-no-existe").status_code == 404
    edit_sin_cambios = {"decision": "edit", "action_id": "a", "proposal_version": 1, "args_hash": "h"}
    assert client.post("/runs/run-x/decisiones", json=edit_sin_cambios).status_code == 422

    # Decidir sobre un pedido que ya no espera nada → 409 (transición imposible).
    run = client.post(f"/conversaciones/{conv}/pedidos", json={"texto": "buscame algo de atención al cliente"}).json()
    rechazo = _decision(run, "reject")
    terminado = client.post(f"/runs/{run['run_id']}/decisiones", json=rechazo).json()
    assert terminado["estado"] == "terminado" and terminado["pendiente"] is None
    assert client.post(f"/runs/{run['run_id']}/decisiones", json=rechazo).status_code == 409


# El ciclo HITL completo por HTTP (C14 Parada C): aprobar la intención → CV en revisión →
# editar (versión +1) → aprobar con la versión vieja = 409 → aprobar la vigente → CV guardado.
def test_ciclo_hitl_por_http(cliente):
    client, servicio = cliente
    conv = client.post("/conversaciones").json()["conv_id"]

    creado = client.post(f"/conversaciones/{conv}/pedidos", json={"texto": "buscame algo de atención al cliente"})
    assert creado.status_code == 201
    run = creado.json()
    assert run["estado"] == "esperando_decision" and run["pendiente"]["tipo"] == "aprobar_intencion"
    assert client.get(f"/runs/{run['run_id']}").json()["pendiente"]["action_id"] == run["pendiente"]["action_id"]

    # La propuesta de adaptar no se edita: 422.
    no_editable = _decision(run, "edit", edited_args={"vacante_id": "otra"})
    assert client.post(f"/runs/{run['run_id']}/decisiones", json=no_editable).status_code == 422

    cv = client.post(f"/runs/{run['run_id']}/decisiones", json=_decision(run, "approve")).json()
    assert cv["estado"] == "esperando_decision" and cv["pendiente"]["tipo"] == "revisar_cv"
    assert cv["pendiente"]["editables"] == ["contenido"]
    v1 = cv["pendiente"]

    editado = client.post(f"/runs/{run['run_id']}/decisiones", json=_decision(
        cv, "edit", edited_args={"contenido": v1["args"]["contenido"] + "\n\nDisponibilidad inmediata."})).json()
    assert editado["pendiente"]["version"] == v1["version"] + 1

    vieja = client.post(f"/runs/{run['run_id']}/decisiones", json=_decision(cv, "approve"))
    assert vieja.status_code == 409  # la aprobación de la v1 ya no representa lo que se ve

    final = client.post(f"/runs/{run['run_id']}/decisiones", json=_decision(editado, "approve")).json()
    assert final["estado"] == "terminado"
    assert servicio.repo.ultimo_cv("local", v1["args"]["vacante_id"], estado="final") is not None

    # Eventos: el JSON y el replay SSE tienen la misma historia (C14 Parada D).
    eventos = client.get(f"/runs/{run['run_id']}/eventos").json()
    replay = client.get(f"/runs/{run['run_id']}/eventos/stream").text
    assert eventos and replay.count("data: ") == len(eventos)
    nombres = [e["event"] for e in eventos]
    assert {"approval_requested", "human_decision", "proposal_edited", "cv_saved"} <= set(nombres)


# Dos clientes, una sola fuente de verdad (C14 Parada E): lo que se hizo por la API aparece en
# el chat que muestra la app, y una propuesta creada en la app se decide por la API.
def test_dos_clientes_un_agente(cliente):
    client, servicio = cliente
    conv = client.post("/conversaciones").json()["conv_id"]
    run = client.post(f"/conversaciones/{conv}/pedidos", json={"texto": "buscame algo de atención al cliente"}).json()

    chat_de_la_app = Conversacion(servicio.agente, conv)
    tipos = [m["tipo"] for m in chat_de_la_app.mensajes()]
    assert tipos[:3] == ["texto", "vacantes", "propuesta"]
    assert chat_de_la_app.activo(chat_de_la_app.mensajes()[-1]) is not None

    client.post(f"/runs/{run['run_id']}/decisiones", json=_decision(run, "reject", comment="no me interesa"))
    assert any("(desde usuario-api)" in m["content"] for m in chat_de_la_app.mensajes())
    assert chat_de_la_app.activo(next(m for m in chat_de_la_app.mensajes() if m["tipo"] == "propuesta")) is None


# Progreso en vivo por SSE: llegan eventos mientras trabaja y termina con el mismo snapshot.
def test_pedido_en_vivo(cliente):
    client, _ = cliente
    conv = client.post("/conversaciones").json()["conv_id"]
    with client.stream("POST", f"/conversaciones/{conv}/pedidos/stream",
                       json={"texto": "buscame algo de atención al cliente"}) as respuesta:
        texto = "".join(respuesta.iter_text())
    bloques = [b for b in texto.split("\n\n") if b.strip()]
    tipos = [b.split("\n")[0].removeprefix("event: ") for b in bloques]
    assert "progreso" in tipos and tipos[-1] == "pausado"
    mensajes = [json.loads(b.split("data: ", 1)[1])["mensaje"] for b in bloques if b.startswith("event: progreso")]
    assert any(m.startswith("Buscando vacantes") for m in mensajes)
    assert any(m.startswith("Evaluando") for m in mensajes)
    final = json.loads(bloques[-1].split("data: ", 1)[1])
    assert final["pendiente"]["tipo"] == "aprobar_intencion"
    assert client.post("/conversaciones/no-existe/pedidos/stream", json={"texto": "hola"}).status_code == 404


# La API no devuelve el contacto del usuario.
def test_perfil_sin_contacto(cliente):
    client, servicio = cliente
    datos = client.get("/perfil").json()
    assert datos["perfil"]["contacto"] == "[oculto]"
    assert "example.com" not in json.dumps(datos)
    conv = client.post("/conversaciones").json()["conv_id"]
    Conversacion(servicio.agente, conv).editar_perfil()
    assert "example.com" not in json.dumps(client.get(f"/conversaciones/{conv}/mensajes").json())


def test_sin_perfil_404(tmp_path):
    api.usar_servicio(_servicio(tmp_path, con_perfil=False))
    with TestClient(api.app) as client:
        assert client.get("/perfil").status_code == 404
    api.usar_servicio(None)


# -- Endpoints que usa la pantalla (C14: la interfaz solo habla HTTP) ---------------------------

CV_FICTICIO = Path(__file__).resolve().parents[1] / "data" / "fixtures" / "cv_ficticio.docx"


def test_onboarding_por_http(tmp_path):
    servicio = _servicio(tmp_path, con_perfil=False)
    api.usar_servicio(servicio)
    with TestClient(api.app) as client:
        conv = client.post("/conversaciones").json()["conv_id"]
        # Archivo de otro tipo → 422; demasiado grande → 413.
        assert client.post(f"/conversaciones/{conv}/cv", files={"archivo": ("cv.txt", b"hola", "text/plain")}).status_code == 422
        grande = b"0" * (10 * 1024 * 1024 + 1)
        assert client.post(f"/conversaciones/{conv}/cv", files={"archivo": ("cv.pdf", grande, "application/pdf")}).status_code == 413

        r = client.post(f"/conversaciones/{conv}/cv", files={"archivo": ("cv_ficticio.docx", CV_FICTICIO.read_bytes())})
        assert r.status_code == 201
        borrador = next(m for m in client.get(f"/conversaciones/{conv}/mensajes").json() if m["tipo"] == "perfil_borrador")
        assert borrador["respondida"] is False

        # Un formulario que no valida → 422, y no se guarda nada.
        malo = {"mensaje_id": borrador["id"], "perfil": {"skills": "no es una lista"}, "preferencias": {}}
        assert client.post(f"/conversaciones/{conv}/perfil/confirmacion", json=malo).status_code == 422
        assert client.get("/perfil").status_code == 404

        bueno = {"mensaje_id": borrador["id"], "perfil": {**borrador["datos"]["perfil"], "contacto": {"email": "a@example.com"}},
                 "preferencias": {"pais_residencia": "AR"}}
        assert client.post(f"/conversaciones/{conv}/perfil/confirmacion", json=bueno).status_code == 200
        assert client.get("/perfil").json()["perfil"]["contacto"] == "[oculto]"
        # El mismo formulario no se confirma dos veces (409).
        assert client.post(f"/conversaciones/{conv}/perfil/confirmacion", json=bueno).status_code == 409
        # El contacto sale solo si se pide (para prellenar el formulario del perfil).
        client.post(f"/conversaciones/{conv}/perfil/edicion")
        assert "a@example.com" not in json.dumps(client.get(f"/conversaciones/{conv}/mensajes").json())
        assert "a@example.com" in json.dumps(client.get(f"/conversaciones/{conv}/mensajes", params={"con_contacto": True}).json())
    api.usar_servicio(None)


def test_perfil_de_ejemplo_solo_en_demo(cliente):
    client, servicio = cliente
    conv = client.post("/conversaciones").json()["conv_id"]
    assert client.post(f"/conversaciones/{conv}/perfil/demo").status_code == 201
    servicio.armado.modo_vivo = True  # como si fuera el modo real
    assert client.post(f"/conversaciones/{conv}/perfil/demo").status_code == 409
    servicio.armado.modo_vivo = False


def test_vacantes_feedback_y_cv_por_http(cliente):
    client, _ = cliente
    conv = client.post("/conversaciones").json()["conv_id"]
    run = client.post(f"/conversaciones/{conv}/pedidos", json={"texto": "buscame algo de atención al cliente"}).json()

    mensajes = client.get(f"/conversaciones/{conv}/mensajes").json()
    tarjetas = next(m for m in mensajes if m["tipo"] == "vacantes")["datos"]["ids"]
    vacantes = client.get("/vacantes", params={"ids": ",".join(tarjetas + ["no-existe"])}).json()
    assert [v["vacante"]["id"] for v in vacantes] == tarjetas and vacantes[0]["evaluacion"]["status"]
    propuesta = next(m for m in mensajes if m["tipo"] == "propuesta")
    assert propuesta["activo"]["action_id"] == run["pendiente"]["action_id"]

    # 👎 con un motivo general → pregunta en el chat → "sí" la guarda como preferencia.
    modalidad = vacantes[0]["vacante"]["modalidad"]
    motivo = {"remoto": "es remota", "hibrido": "es híbrida", "presencial": "es presencial"}[modalidad]
    pregunta = client.post(f"/conversaciones/{conv}/feedback",
                           json={"vacante_id": tarjetas[0], "interes": False, "motivo": f"{motivo}, no me sirve"}).json()
    assert pregunta["pregunta"]
    mensaje = next(m for m in client.get(f"/conversaciones/{conv}/mensajes").json() if m["tipo"] == "pregunta_preferencia")
    assert client.post(f"/conversaciones/{conv}/preferencias/respuesta",
                       json={"mensaje_id": mensaje["id"], "acepta": True}).status_code == 200
    assert client.post(f"/conversaciones/{conv}/preferencias/respuesta",
                       json={"mensaje_id": mensaje["id"], "acepta": True}).status_code == 409
    assert modalidad not in (client.get("/perfil").json()["preferencias"]["modalidad"] or [modalidad + "-x"])
    assert client.post(f"/conversaciones/{conv}/feedback",
                       json={"vacante_id": "no-existe", "interes": True}).status_code == 404


def test_cv_final_pdf_y_markdown(cliente):
    client, _ = cliente
    conv = client.post("/conversaciones").json()["conv_id"]
    run = client.post(f"/conversaciones/{conv}/pedidos", json={"texto": "buscame algo de atención al cliente"}).json()
    cv = client.post(f"/runs/{run['run_id']}/decisiones", json=_decision(run, "approve")).json()
    client.post(f"/runs/{run['run_id']}/decisiones", json=_decision(cv, "approve"))
    finales = client.get("/cvs").json()
    assert len(finales) == 1 and finales[0]["titulo"]
    pdf = client.get(f"/cvs/{finales[0]['vacante_id']}/pdf")
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")
    assert pdf.headers["content-type"] == "application/pdf"
    assert client.get(f"/cvs/{finales[0]['vacante_id']}/markdown").text.startswith("#")
    assert client.get("/cvs/no-existe/pdf").status_code == 404


def test_vacante_pegada_por_http(cliente):
    client, _ = cliente
    conv = client.post("/conversaciones").json()["conv_id"]
    assert client.post(f"/conversaciones/{conv}/vacantes", json={"texto": "Busco dev"}).status_code == 422
    r = client.post(f"/conversaciones/{conv}/vacantes", json={
        "texto": "Operador/a de atención al cliente. Atención telefónica, chat y CRM. Remoto desde Argentina."})
    assert r.status_code == 201 and r.json()["fuente"] == "manual"
    assert client.get(f"/conversaciones/{conv}/mensajes").json()[-1]["tipo"] == "vacantes"
    assert client.post(f"/conversaciones/{conv}/vacantes", json={"texto": "x" * 20001}).status_code == 422


def test_inspeccion_conversaciones_y_borrado(cliente):
    client, _ = cliente
    conv = client.post("/conversaciones").json()["conv_id"]
    vacia = client.get(f"/conversaciones/{conv}/inspeccion").json()
    assert vacia["run_id"] is None and vacia["memoria"]
    client.post(f"/conversaciones/{conv}/pedidos", json={"texto": "buscame algo de atención al cliente"})
    datos = client.get(f"/conversaciones/{conv}/inspeccion").json()
    assert datos["traza"] and datos["estado"]["proximo_nodo"] == "aprobar_intencion"
    assert datos["contexto"]["secciones"]
    assert "example.com" not in json.dumps(datos)
    assert next(c for c in client.get("/conversaciones").json() if c["conv_id"] == conv)["pendientes"] == 1
    assert client.post(f"/conversaciones/{conv}/sincronizar").status_code == 200

    otra = client.post("/conversaciones").json()["conv_id"]
    assert client.delete(f"/conversaciones/{otra}").status_code == 204
    assert client.delete(f"/conversaciones/{otra}").status_code == 404

    assert client.delete("/datos").status_code == 422  # sin confirmar no borra
    assert client.delete("/datos", params={"confirmar": True}).status_code == 204
    assert client.get("/perfil").status_code == 404 and client.get("/conversaciones").json() == []


def test_swagger_publica_las_respuestas(cliente):
    client, _ = cliente
    contrato = client.get("/openapi.json").json()
    decisiones = contrato["paths"]["/runs/{run_id}/decisiones"]["post"]["responses"]
    assert {"200", "404", "409", "422"} <= set(decisiones)
    assert "RunOut" in json.dumps(decisiones["200"])  # la respuesta tiene esquema, no un dict suelto


# R27: la marca "(desde …)" aparece solo si la decisión no la tomó la interfaz de Scout.
def test_etiqueta_segun_quien_decide(cliente):
    client, servicio = cliente
    conv = client.post("/conversaciones").json()["conv_id"]
    run = client.post(f"/conversaciones/{conv}/pedidos", json={"texto": "buscame algo de atención al cliente"}).json()
    client.post(f"/runs/{run['run_id']}/decisiones", json={**_decision(run, "approve"), "actor": "usuario"})
    textos = [m["content"] for m in client.get(f"/conversaciones/{conv}/mensajes").json()]
    assert "✅ Sí, adaptalo" in textos and not any("(desde" in t for t in textos)


# R23: cerrar el servicio espera al pedido en curso (no cierra la base debajo del agente).
def test_cierre_espera_al_pedido_en_curso(tmp_path):
    import threading
    import time

    servicio = _servicio(tmp_path)
    cerrado = threading.Event()
    with servicio.lock:  # un "pedido" en curso
        hilo = threading.Thread(target=lambda: (servicio.close(espera_s=5), cerrado.set()))
        hilo.start()
        time.sleep(0.3)
        assert not cerrado.is_set()  # todavía esperando
    hilo.join(timeout=5)
    assert cerrado.is_set()


# R17: una carpeta de datos relativa es relativa al proyecto, no a donde se corre el comando.
def test_datos_relativos_al_proyecto(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    settings = ScoutSettings(scout_data_dir=Path("data"))
    assert settings.scout_data_dir == Path(__file__).resolve().parents[1] / "data"


# R9: en Docker, la interfaz no recibe la configuración (ni la API key) y no monta el volumen.
def test_compose_ui_sin_secretos_ni_volumen():
    import yaml

    compose = yaml.safe_load((Path(__file__).resolve().parents[1] / "docker-compose.yml").read_text())
    ui, api_ = compose["services"]["ui"], compose["services"]["api"]
    assert "env_file" not in ui and "volumes" not in ui
    assert ui["environment"]["SCOUT_API_URL"] == "http://api:8000"
    assert "env_file" in api_ and api_["volumes"] == ["scout_runtime:/app/runtime"]
