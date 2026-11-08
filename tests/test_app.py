"""La interfaz de punta a punta en modo demo, con el runner de tests de Streamlit (sin navegador)."""

from pathlib import Path

import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

APP = str(Path(__file__).resolve().parents[1] / "app" / "streamlit_app.py")


@pytest.fixture
def app(tmp_path, monkeypatch):
    # Modo demo y datos en una carpeta temporal: las variables de entorno pisan cualquier .env.
    monkeypatch.setenv("USE_REAL_GEMINI", "0")
    monkeypatch.setenv("SCOUT_DATA_DIR", str(tmp_path))
    st.cache_resource.clear()
    prueba = AppTest.from_file(APP, default_timeout=60)
    prueba.run()
    yield prueba
    st.cache_resource.clear()


def _boton(prueba, etiqueta):
    return next(b for b in prueba.button if b.label == etiqueta)


def _textos(prueba):
    return " ".join(m.value for m in prueba.markdown)


def test_recorrido_completo_en_un_solo_chat(app):
    # 1. Sin perfil, Scout pide el CV en el chat; el perfil se revisa y confirma ahí mismo.
    assert "adjuntá tu CV" in _textos(app)
    _boton(app, "Usar el perfil de ejemplo (demo)").click().run()
    assert app.text_input[0].value == "Valeria Ficticia Rinaldi"  # formulario precargado en el chat
    app.multiselect[0].set_value(["remoto"])
    _boton(app, "Confirmar perfil y preferencias").click().run()
    assert not app.exception and "✅ Confirmé mi perfil" in _textos(app)

    # 2. Pedido en el chat → en el mismo chat aparecen las vacantes y la propuesta (HITL 1).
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

    # 4. En el mismo chat queda el CV listo para descargar, y las decisiones como mensajes del usuario.
    assert "listo para descargar" in _textos(app)
    assert any("Descargar PDF" in str(b.proto) for b in app.get("download_button"))
    assert "✅ Sí, adaptalo" in _textos(app) and "✅ Acepto el CV" in _textos(app)
    assert not [b for b in app.button if b.label == "✅ Sí, adaptalo"]  # ya respondida: sin botones


# Conversaciones separadas y panel de inspección.
def test_conversaciones_y_panel(app):
    _boton(app, "Usar el perfil de ejemplo (demo)").click().run()
    _boton(app, "Confirmar perfil y preferencias").click().run()
    app.chat_input[0].set_value("buscame algo de atención al cliente").run()
    assert "¿Te adapto el CV" in _textos(app)

    # El panel muestra traza, state (esperando la decisión), contexto y memoria del último pedido.
    app.toggle(key="ver_panel").set_value(True).run()
    assert not app.exception
    assert [t.label for t in app.tabs] == ["Traza", "State", "Contexto", "Memoria"]
    assert any("aprobar_intencion" in m.value for m in app.markdown)

    # Una conversación nueva arranca con el chat vacío, pero el perfil se comparte (no pide el CV).
    _boton(app, "➕ Nueva conversación").click().run()
    assert "¿Te adapto el CV" not in _textos(app) and "adjuntá tu CV" not in _textos(app)
    assert "Contame qué buscás" in _textos(app)
    # La conversación anterior sigue ahí, marcada como pendiente.
    anterior = next(b for b in app.button if b.label.startswith("⏸ "))
    anterior.click().run()
    assert "¿Te adapto el CV" in _textos(app)
