"""Lo que pasa fuera del agente también se traza y cuesta (revisión del 24/11).

Leer el CV, confirmar el perfil y pegar una vacante usan el modelo sin pasar por el grafo. Antes no
dejaban rastro en la traza ni sumaban al costo, y si Gemini fallaba la API devolvía 500 sin ningún
mensaje en el chat. Ahora cada una es una "operación" con su id, sus tokens y su costo, sin
contenido personal, y se borra con la conversación o con "Borrar todo".
"""

from fastapi.testclient import TestClient
import pytest

from scout import api
from scout.llm.errors import CuotaAgotadaError
from tests.test_api import CV_FICTICIO, _servicio

# Datos personales del CV ficticio (scripts/crear_cv_ficticio.py): nunca pueden llegar a la traza.
DATOS_DEL_CV = ["valeria.rinaldi@example.com", "99.123.456", "5555-0142", "14/03/1995", "Av. Inventada", "Valeria"]
VACANTE = ("Operador/a de atención al cliente. Atención telefónica y chat, uso de CRM, registro de reclamos. "
           "Trabajo remoto desde Argentina.")


@pytest.fixture
def cliente(tmp_path):
    servicio = _servicio(tmp_path, con_perfil=False)
    api.usar_servicio(servicio)
    with TestClient(api.app) as client:
        yield client, servicio
    api.usar_servicio(None)


def _subir_cv(client, conv):
    return client.post(f"/conversaciones/{conv}/cv", files={"archivo": ("cv_ficticio.docx", CV_FICTICIO.read_bytes())})


def _confirmar(client, conv, preferencias=None):
    borrador = next(m for m in client.get(f"/conversaciones/{conv}/mensajes", params={"con_contacto": True}).json()
                    if m["tipo"] == "perfil_borrador")
    perfil = borrador["datos"]["perfil"]
    r = client.post(f"/conversaciones/{conv}/perfil/confirmacion", json={
        "mensaje_id": borrador["id"], "perfil": perfil,
        "preferencias": preferencias or {"modalidad": ["remoto"], "pais_residencia": "AR"}})
    assert r.status_code == 200, r.text


# Cargar el CV y confirmar el perfil quedan en la traza con números y resultados, sin datos personales.
def test_cv_y_perfil_en_la_traza_sin_datos_personales(cliente):
    client, servicio = cliente
    conv = client.post("/conversaciones").json()["conv_id"]
    assert _subir_cv(client, conv).status_code == 201
    _confirmar(client, conv)

    eventos = [e for e in servicio.agente.traces.read_all() if e["run_id"].startswith("op-")]
    assert [e["event"] for e in eventos] == ["cv_procesado", "perfil_confirmado"]
    cv, perfil = (e["payload"] for e in eventos)
    assert cv["resultado"] == "ok" and cv["formato"] == "docx"
    assert cv["datos_ocultados"]["email"] == 1 and cv["datos_ocultados"]["dni"] == 1
    assert cv["habilidades"] > 0 and cv["input_tokens"] > 0 and cv["costo_usd"] > 0 and cv["ms"] >= 0
    assert perfil["resultado"] == "ok" and perfil["desde"] == "borrador" and "modalidad" in perfil["preferencias"]
    assert all(e["session_id"] == conv for e in eventos)

    traza = servicio.agente.settings.trace_path.read_text(encoding="utf-8")
    assert not [dato for dato in DATOS_DEL_CV if dato in traza]
    assert "cv_ficticio" not in traza  # el nombre del archivo suele tener el de la persona


# El costo de leer el CV se suma a la conversación, igual en la barra lateral y en la pestaña Pedidos.
def test_el_costo_fuera_del_agente_suma_a_la_conversacion(cliente):
    client, _ = cliente
    conv = client.post("/conversaciones").json()["conv_id"]
    _subir_cv(client, conv)
    _confirmar(client, conv)
    client.post(f"/conversaciones/{conv}/pedidos", json={"texto": "buscame algo de atención al cliente"})

    pedidos = client.get(f"/conversaciones/{conv}/pedidos").json()
    # Del más nuevo al más viejo; el perfil confirmado no usa el modelo: está en la traza, no acá.
    assert [p["tipo"] for p in pedidos] == ["pedido", "operacion"]
    assert pedidos[1]["objetivo"] == "Carga del CV"
    assert pedidos[1]["costo_usd"] > 0 and pedidos[1]["stop_reason"] == "listo"

    lateral = next(c for c in client.get("/conversaciones").json() if c["conv_id"] == conv)
    assert lateral["costo_usd"] == round(sum(p["costo_usd"] for p in pedidos), 6)
    assert lateral["tokens"] == sum(p["input_tokens"] + p["output_tokens"] for p in pedidos)

    panel = client.get(f"/conversaciones/{conv}/inspeccion").json()
    assert panel["pedidos"] == pedidos
    assert [f["actor"] for f in panel["fuera_del_agente"]] == ["carga del CV", "vos"]
    assert "ocultó antes del modelo: email 1" in panel["fuera_del_agente"][0]["detalle"]
    assert panel["fuera_del_agente"][0]["nivel"] == "ok"


# Sin pedidos al agente, el panel igual muestra la carga del CV (antes: "Todavía no hay pedidos" y nada).
def test_panel_sin_pedidos_muestra_la_carga_del_cv(cliente):
    client, _ = cliente
    conv = client.post("/conversaciones").json()["conv_id"]
    _subir_cv(client, conv)
    panel = client.get(f"/conversaciones/{conv}/inspeccion").json()
    assert panel["run_id"] is None and panel["traza"] == []
    assert len(panel["fuera_del_agente"]) == 1 and panel["pedidos"][0]["objetivo"] == "Carga del CV"


# Si Gemini no responde al leer el CV: 503 con el motivo, el chat lo explica y queda en la traza.
def test_cv_con_gemini_sin_cuota(cliente, monkeypatch):
    client, servicio = cliente
    conv = client.post("/conversaciones").json()["conv_id"]

    async def sin_cuota(*args, **kwargs):
        raise CuotaAgotadaError("429 per day")

    monkeypatch.setattr(servicio.agente.provider, "agenerate", sin_cuota)
    r = _subir_cv(client, conv)
    assert r.status_code == 503 and "cuota diaria" in r.json()["detail"]
    ultimo = client.get(f"/conversaciones/{conv}/mensajes").json()[-1]
    assert ultimo["role"] == "assistant" and "No pude leer tu CV" in ultimo["content"]
    evento = next(e for e in servicio.agente.traces.read_all() if e["event"] == "cv_procesado")
    assert evento["payload"]["resultado"] == "error" and evento["payload"]["error_type"] == "CuotaAgotadaError"
    assert client.get(f"/conversaciones/{conv}/pedidos").json()[0]["stop_reason"] == "Gemini no respondió"


# Un archivo sin texto (PDF escaneado) no llama al modelo, pero también queda registrado.
def test_cv_ilegible_queda_registrado(cliente):
    client, servicio = cliente
    conv = client.post("/conversaciones").json()["conv_id"]
    assert client.post(f"/conversaciones/{conv}/cv",
                       files={"archivo": ("cv.pdf", b"%PDF-1.4 roto", "application/pdf")}).status_code == 201
    evento = next(e for e in servicio.agente.traces.read_all() if e["event"] == "cv_procesado")
    assert evento["payload"]["resultado"] == "ilegible" and evento["payload"]["input_tokens"] == 0


# La vacante pegada suma extracción + evaluación; si Gemini falla, 503 y mensaje en el chat.
def test_vacante_pegada_traza_y_falla(cliente, monkeypatch):
    client, servicio = cliente
    conv = client.post("/conversaciones").json()["conv_id"]
    _subir_cv(client, conv)
    _confirmar(client, conv)

    assert client.post(f"/conversaciones/{conv}/vacantes", json={"texto": VACANTE}).status_code == 201
    evento = [e for e in servicio.agente.traces.read_all() if e["event"] == "vacante_pegada"][-1]["payload"]
    assert evento["resultado"] == "ok" and evento["vacante_id"].startswith("manual:")
    assert evento["evaluacion"]["status"] and evento["input_tokens"] > 0
    assert VACANTE[:30] not in servicio.agente.settings.trace_path.read_text(encoding="utf-8")

    async def saturado(*args, **kwargs):
        from scout.llm.errors import TransientProviderError
        raise TransientProviderError("503 high demand")

    monkeypatch.setattr(servicio.agente.provider, "agenerate", saturado)
    r = client.post(f"/conversaciones/{conv}/vacantes", json={"texto": VACANTE + " Otra más."})
    assert r.status_code == 503 and "mucha demanda" in r.json()["detail"]
    assert "No pude leer la vacante" in client.get(f"/conversaciones/{conv}/mensajes").json()[-1]["content"]


# Borrar la conversación se lleva sus operaciones de la traza; "Borrar todo", las de todas.
def test_borrados_se_llevan_las_operaciones(cliente):
    client, servicio = cliente
    borrar = client.post("/conversaciones").json()["conv_id"]
    queda = client.post("/conversaciones").json()["conv_id"]
    _subir_cv(client, borrar)
    _subir_cv(client, queda)

    assert client.delete(f"/conversaciones/{borrar}").status_code == 204
    sesiones = {e["session_id"] for e in servicio.agente.traces.read_all()}
    assert sesiones == {queda}
    assert servicio.repo.operaciones("local", conv_id=borrar) == []

    assert client.delete("/datos", params={"confirmar": True}).status_code == 204
    assert servicio.agente.traces.read_all() == [] and servicio.repo.operaciones("local") == []


# La traza muestra el costo igual que el resto de la pantalla (`app/formato.usd`): "USD 0,0003".
def test_usd_de_la_traza_igual_que_la_pantalla():
    import importlib.util
    from pathlib import Path

    from scout.inspeccion import _usd

    ruta = Path(__file__).resolve().parents[1] / "app" / "formato.py"
    spec = importlib.util.spec_from_file_location("formato_app", ruta)
    formato = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(formato)
    for valor in (None, 0, 0.000266, 0.00004, 0.0234, 1.5):
        assert _usd(valor) == formato.usd(valor), valor


# El feedback y la preferencia que propone quedan en la traza (sección 12 los prometía y no existían).
# El motivo escrito por el usuario no va a la traza: solo si lo hubo.
def test_feedback_y_preferencia_en_la_traza(cliente):
    client, servicio = cliente
    conv = client.post("/conversaciones").json()["conv_id"]
    _subir_cv(client, conv)
    _confirmar(client, conv, {"pais_residencia": "AR"})  # sin modalidad: así hay algo nuevo para proponer
    run = client.post(f"/conversaciones/{conv}/pedidos", json={"texto": "buscame algo de atención al cliente"}).json()
    vacante_id = run["pendiente"]["args"]["vacante_id"]
    motivo = "no me sirve porque es remota"
    r = client.post(f"/conversaciones/{conv}/feedback",
                    json={"vacante_id": vacante_id, "interes": False, "motivo": motivo})
    assert r.status_code == 200, r.text
    pregunta = next(m for m in client.get(f"/conversaciones/{conv}/mensajes").json()
                    if m["tipo"] == "pregunta_preferencia")
    client.post(f"/conversaciones/{conv}/preferencias/respuesta", json={"mensaje_id": pregunta["id"], "acepta": True})

    eventos = {e["event"]: e["payload"] for e in servicio.agente.traces.read_all() if e["run_id"].startswith("op-")}
    assert eventos["feedback"]["interes"] is False and eventos["feedback"]["con_motivo"] is True
    assert eventos["preference_proposed"]["campo"] == eventos["preference_saved"]["campo"] == "modalidad"
    assert motivo not in servicio.agente.settings.trace_path.read_text(encoding="utf-8")
    actores = [f["actor"] for f in client.get(f"/conversaciones/{conv}/inspeccion").json()["fuera_del_agente"]]
    assert actores[-3:] == ["vos", "código", "vos"]
    assert all(p["objetivo"] in ("Carga del CV",) or p["tipo"] == "pedido"
               for p in client.get(f"/conversaciones/{conv}/pedidos").json())
