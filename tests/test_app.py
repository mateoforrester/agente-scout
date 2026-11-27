"""La interfaz de punta a punta: Streamlit → HTTP → FastAPI → agente.

Cada test levanta la API de verdad (Uvicorn en un thread, puerto libre, modo demo, datos en una
carpeta temporal) y corre la app con el runner de tests de Streamlit apuntando a esa URL. Así se
prueba lo mismo que en el navegador: la pantalla no toca el agente, le habla a la API.
"""

from pathlib import Path
import re
import threading
import time

from fastapi import FastAPI
import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest
import uvicorn

from scout import api
from scout.agent import ScoutAgent
from scout.app_factory import AgenteArmado
from scout.config import ScoutSettings
from scout.demo import proveedor_demo
from scout.servicio import ScoutService
from scout.sources import FixtureSource
from scout.sources.detalle import FixtureDetalleFetcher

RAIZ = Path(__file__).resolve().parents[1]
APP = str(RAIZ / "app" / "streamlit_app.py")


def _levantar(aplicacion) -> tuple[uvicorn.Server, threading.Thread, str]:
    servidor = uvicorn.Server(uvicorn.Config(aplicacion, host="127.0.0.1", port=0, log_level="warning", access_log=False))
    hilo = threading.Thread(target=servidor.run, daemon=True)
    hilo.start()
    for _ in range(200):
        if servidor.started:
            break
        time.sleep(0.05)
    puerto = servidor.servers[0].sockets[0].getsockname()[1]
    return servidor, hilo, f"http://127.0.0.1:{puerto}"


def _apagar(servidor: uvicorn.Server, hilo: threading.Thread) -> None:
    servidor.should_exit = True
    hilo.join(timeout=10)


@pytest.fixture
def url_api(tmp_path):
    agente = ScoutAgent(ScoutSettings(scout_data_dir=tmp_path, scout_offline=True), "local",
                        provider=proveedor_demo(), sources=[FixtureSource()], fetcher=FixtureDetalleFetcher())
    servicio = ScoutService(armado=AgenteArmado(agente, modo_vivo=False, vacantes_reales=False))
    api.usar_servicio(servicio)
    servidor, hilo, url = _levantar(api.app)
    yield url
    _apagar(servidor, hilo)
    api.usar_servicio(None)


def _abrir(url: str, monkeypatch) -> AppTest:
    monkeypatch.setenv("SCOUT_API_URL", url)
    st.cache_resource.clear()
    prueba = AppTest.from_file(APP, default_timeout=60)
    prueba.run()
    return prueba


@pytest.fixture
def app(url_api, monkeypatch):
    prueba = _abrir(url_api, monkeypatch)
    yield prueba
    st.cache_resource.clear()


def _boton(prueba, etiqueta):
    return next(b for b in prueba.button if b.label == etiqueta)


def _textos(prueba):
    return " ".join(m.value for m in prueba.markdown)


def test_recorrido_completo_en_un_solo_chat(app):
    # 1. Sin perfil, Scout pide el CV en el chat; el perfil se revisa y confirma ahí mismo.
    assert not app.exception and "adjuntá tu CV" in _textos(app)
    _boton(app, "Usar el perfil de ejemplo (demo)").click().run()
    assert app.text_input[0].value == "Valeria Ficticia Rinaldi"  # formulario precargado en el chat
    app.multiselect[0].set_value(["remoto"])
    _boton(app, "Confirmar perfil y preferencias").click().run()
    assert not app.exception and "✅ Confirmé mi perfil" in _textos(app)

    # 2. Pedido en el chat (con el progreso en vivo) → vacantes y propuesta (HITL 1).
    app.chat_input[0].set_value("buscame algo de atención al cliente").run()
    assert not app.exception
    assert "Encontré" in _textos(app) and "¿Te adapto el CV" in _textos(app)
    _boton(app, "✅ Sí, adaptalo").click().run()

    # 3. El CV aparece en el chat (HITL 2): preview, editar con aviso y aceptar.
    assert "Te dejo el CV adaptado" in _textos(app)
    _boton(app, "✏️ Editar").click().run()
    area = next(t for t in app.text_area if t.label == "Editá tu CV")
    area.set_value(area.value + "\n- Manejo de Zendesk").run()
    _boton(app, "Guardar edición").click().run()
    assert any("Zendesk" in w.value for w in app.warning)  # avisa lo que no está en el perfil
    _boton(app, "✅ Aceptar").click().run()
    assert not app.exception

    # 4. En el mismo chat queda el CV listo para descargar, y las decisiones como mensajes del usuario
    # (sin la marca "desde la API": las tomó la pantalla de Scout).
    textos = _textos(app)
    assert "listo para descargar" in textos
    assert any("Descargar PDF" in str(b.proto) for b in app.get("download_button"))
    assert "✅ Sí, adaptalo" in textos and "✅ Acepto el CV" in textos and "(desde" not in textos
    assert not [b for b in app.button if b.label == "✅ Sí, adaptalo"]  # ya respondida: sin botones


# Conversaciones separadas y panel de inspección (todo por la API).
def test_conversaciones_y_panel(app):
    _boton(app, "Usar el perfil de ejemplo (demo)").click().run()
    _boton(app, "Confirmar perfil y preferencias").click().run()
    app.chat_input[0].set_value("buscame algo de atención al cliente").run()
    assert "¿Te adapto el CV" in _textos(app)

    assert app.toggle(key="ver_panel").value is True  # el panel está prendido por defecto
    assert not app.exception
    assert [t.label for t in app.tabs] == ["Traza", "Modelo", "Pedidos", "State", "Contexto", "Memoria", "Nodo"]
    assert any("aprobar_intencion" in m.value for m in app.markdown)

    # Una conversación nueva arranca vacía, pero el perfil se comparte (no pide el CV).
    _boton(app, "➕ Nueva conversación").click().run()
    assert "¿Te adapto el CV" not in _textos(app) and "adjuntá tu CV" not in _textos(app)
    assert "Contame qué buscás" in _textos(app)
    anterior = next(b for b in app.button if b.label.startswith("⏸ "))
    anterior.click().run()
    assert "¿Te adapto el CV" in _textos(app)


# Feedback con su pregunta y vacante pegada a mano, desde la pantalla.
def test_feedback_y_vacante_pegada(app):
    _boton(app, "Usar el perfil de ejemplo (demo)").click().run()
    _boton(app, "Confirmar perfil y preferencias").click().run()
    app.chat_input[0].set_value("buscame algo de atención al cliente").run()
    _boton(app, "✖️ No").click().run()

    no_me_interesa = next(b for b in app.button if b.label == "👎 No me interesa")
    clave = no_me_interesa.key.removeprefix("no-")
    app.text_input(key=f"motivo-{clave}").set_value("es remota, no me sirve")  # la vacante del fixture es remota
    no_me_interesa.click().run()
    assert not app.exception
    _boton(app, "Sí, de ahora en más").click().run()
    assert "Guardé la preferencia" in _textos(app)

    app.text_area(key="texto_manual").set_value(
        "Operador/a de atención al cliente. Atención telefónica y chat, uso de CRM, registro de reclamos. "
        "Trabajo remoto desde Argentina.")
    _boton(app, "Registrar y evaluar").click().run()
    assert not app.exception and "La evalué contra tu perfil" in _textos(app)


# Lo que pasa en Swagger se ve en la pantalla: dos clientes, una fuente de verdad.
def test_lo_hecho_en_swagger_aparece_en_la_pantalla(app, url_api):
    import httpx

    _boton(app, "Usar el perfil de ejemplo (demo)").click().run()
    _boton(app, "Confirmar perfil y preferencias").click().run()
    app.chat_input[0].set_value("buscame algo de atención al cliente").run()

    with httpx.Client(base_url=url_api) as swagger:
        conv = swagger.get("/conversaciones").json()[0]["conv_id"]
        propuesta = next(m for m in swagger.get(f"/conversaciones/{conv}/mensajes").json() if m["activo"])
        pausa = propuesta["activo"]
        r = swagger.post(f"/runs/{propuesta['run_id']}/decisiones", json={
            "decision": "reject", "action_id": pausa["action_id"], "proposal_version": pausa["version"],
            "args_hash": pausa["args_hash"]})
        assert r.status_code == 200
    app.run()
    assert "(desde usuario-api)" in _textos(app)
    assert not [b for b in app.button if b.label == "✅ Sí, adaptalo"]


# Sin API, o con otra API en esa URL, la pantalla avisa en vez de romperse.
def test_sin_api(monkeypatch):
    prueba = _abrir("http://127.0.0.1:9", monkeypatch)
    assert not prueba.exception and any("No encuentro la API de Scout" in e.value for e in prueba.error)


def test_otra_api_en_el_mismo_puerto(monkeypatch):
    otra = FastAPI()
    otra.get("/health/ready")(lambda: {"status": "ready"})
    servidor, hilo, url = _levantar(otra)
    try:
        prueba = _abrir(url, monkeypatch)
        assert not prueba.exception and any("otra API, no Scout" in e.value for e in prueba.error)
    finally:
        _apagar(servidor, hilo)


# La interfaz no importa el agente: solo habla HTTP.
def test_la_interfaz_no_importa_el_agente():
    for archivo in (RAIZ / "app").glob("*.py"):
        codigo = archivo.read_text(encoding="utf-8")
        assert not re.search(r"^\s*(from|import)\s+scout\b", codigo, re.MULTILINE), archivo.name


# -- Panel "Actividad del agente" -----------------------------------------------------------------

def _dot(prueba) -> str:
    graficos = prueba.get("graphviz_chart")
    assert graficos, "el panel tiene que dibujar el grafo"
    return graficos[0].proto.spec


def _color_de(dot: str, nodo: str) -> str:
    linea = next(l for l in dot.splitlines() if l.strip().startswith(f'"{nodo}" ['))
    return re.search(r'fillcolor="([^"]+)"', linea).group(1)


def test_panel_en_vivo_con_grafo_contadores_y_costos(app):
    from estilo import COLORES  # paleta de la interfaz (app/ está en el path del runner de la app)

    # Sin pedidos: el grafo está, todo en gris, con su leyenda y un estado vacío cuidado.
    assert all(_color_de(_dot(app), n) == COLORES["sin_ejecutar"][0] for n in ("preparar", "decidir"))
    assert "Todavía no hay pedidos" in _textos(app) and "no se ejecutó" in _textos(app)

    _boton(app, "Usar el perfil de ejemplo (demo)").click().run()
    _boton(app, "Confirmar perfil y preferencias").click().run()
    app.chat_input[0].set_value("buscame algo de atención al cliente").run()
    assert not app.exception

    # Después del pedido: lo recorrido en verde, la pausa en ámbar, lo que no se ejecutó en gris.
    dot = _dot(app)
    assert _color_de(dot, "preparar") == COLORES["hecho"][0]
    assert _color_de(dot, "ejecutar_tool") == COLORES["hecho"][0]
    assert _color_de(dot, "aprobar_intencion") == COLORES["esperando"][0]
    assert _color_de(dot, "generar_cv") == COLORES["sin_ejecutar"][0]
    assert "style=dashed" in dot  # las rutas condicionales se ven punteadas

    textos = _textos(app)
    assert "Esperando tu decisión" in textos and "decisiones del agente" in textos
    assert "Decidido por" in textos and "1 pausa" in textos
    assert "tokens · USD" in textos  # costo del pedido debajo de su respuesta y en la barra lateral

    # Elegir un nodo muestra su ficha (qué hace, quién decide, dónde está).
    app.selectbox(key="nodo_sel").set_value("aprobar_intencion").run()
    assert "Quién decide" in _textos(app) and "aprobar_intencion()" in _textos(app)
    assert 'color="#7c3aed"' in _dot(app)  # el nodo elegido se marca en el grafo

    # Ocultar el panel no rompe nada: el chat sigue igual.
    app.toggle(key="ver_panel").set_value(False).run()
    assert not app.exception and not app.get("graphviz_chart") and "¿Te adapto el CV" in _textos(app)


# La interfaz no escribe nombres de nodos a mano: el grafo sale de /arquitectura (del grafo compilado).
def test_la_interfaz_no_hardcodea_el_grafo():
    from scout.agent.graph import NODOS_INFO

    codigo = " ".join(f.read_text(encoding="utf-8") for f in (RAIZ / "app").glob("*.py"))
    for nodo in NODOS_INFO:
        assert f'"{nodo}"' not in codigo and f"'{nodo}'" not in codigo, nodo


# Barra lateral: perfil, borrar la única conversación y "Borrar todo" que no
# queda armado después de usarse.
def test_barra_lateral(app):
    _boton(app, "Usar el perfil de ejemplo (demo)").click().run()
    _boton(app, "Confirmar perfil y preferencias").click().run()
    assert any("Valeria" in m.value for m in app.sidebar.markdown)  # el nombre, junto a su botón
    _boton(app, "Ver o editar mi perfil").click().run()
    assert not app.exception and app.get("form")

    # La conversación abierta no tiene menú para borrarse; las otras sí (⋮ → "Borrar conversación").
    app.chat_input[0].set_value("buscame algo de atención al cliente").run()
    assert not [b for b in app.button if b.label == "🗑️ Borrar conversación"]
    _boton(app, "➕ Nueva conversación").click().run()
    vieja = [b.label for b in app.button if "atención al cliente" in b.label]
    assert vieja  # la de la búsqueda quedó como otra conversación, con su menú
    _boton(app, "🗑️ Borrar conversación").click().run()
    assert not app.exception and not [b for b in app.button if b.label in vieja]

    app.checkbox(key="confirmar_borrar_todo").check().run()
    _boton(app, "Borrar todo").click().run()
    assert not app.exception
    assert app.checkbox(key="confirmar_borrar_todo").value is False
    assert not [b for b in app.button if b.label == "Borrar todo"]
