"""Piezas de la interfaz que se prueban sin pantalla: PDF, vacante pegada y modo demo."""

import asyncio

import pytest
from pypdf import PdfReader

from scout.config import ScoutSettings
from scout.demo import perfil_demo, proveedor_demo
from scout.cv.exportar import cv_a_pdf
from scout.llm import FakeProvider
from scout.vacante_manual import VacanteManualError, extraer_vacante

CV = """# Valeria Ficticia Rinaldi

valeria@example.com · CABA

## Resumen
Profesional de atención al cliente con 4 años de experiencia.

## Experiencia
### Operadora de atención al cliente · Contacto Sur (2022-03 – actual)
- Atendí consultas de clientes por teléfono y chat
- Registré reclamos en el CRM

## Idiomas
- Inglés (Avanzado)"""


# El PDF sale del mismo Markdown del preview: lo que se aprueba es lo que se descarga.
def test_cv_a_pdf(tmp_path):
    pdf = cv_a_pdf(CV, titulo="CV adaptado")
    assert pdf.startswith(b"%PDF")
    ruta = tmp_path / "cv.pdf"
    ruta.write_bytes(pdf)
    texto = " ".join((p.extract_text() or "") for p in PdfReader(ruta).pages)
    for parte in ["Valeria Ficticia Rinaldi", "Operadora de atención al cliente", "Registré reclamos en el CRM",
                  "Inglés (Avanzado)"]:
        assert parte in texto


# Vacante pegada a mano: lo que el texto no dice queda vacío; un sueldo no mensual no se usa.
def test_vacante_pegada():
    texto = ("Recepcionista para clínica en Rosario. Atención de pacientes, agenda de turnos y cobros. "
             "Lunes a viernes de 8 a 16 hs. Se ofrece 1.200.000 ARS anuales.")
    respuesta = ('{"titulo": "Recepcionista", "empresa": null, "modalidad": "presencial", "paises_elegibles": ["Argentina"],'
                 ' "sueldo_min": 1200000, "sueldo_max": null, "moneda": "ARS", "sueldo_mensual": false, "seniority": null}')
    provider = FakeProvider(responses=[respuesta])
    vacante = asyncio.run(extraer_vacante(provider, texto, retry_base_delay_seconds=0))
    assert vacante.fuente == "manual" and vacante.id.startswith("manual:")
    assert vacante.empresa == "Empresa no informada" and vacante.modalidad == "presencial"
    assert vacante.paises_elegibles == ["AR"] and vacante.sueldo_min is None and vacante.moneda is None
    assert "<vacante>" in provider.calls[0]  # contenido no confiable delimitado
    # Pegar la misma vacante dos veces da el mismo id: no se duplica.
    assert asyncio.run(extraer_vacante(FakeProvider(responses=[respuesta]), texto)).id == vacante.id


def test_vacante_pegada_muy_corta():
    with pytest.raises(VacanteManualError):
        asyncio.run(extraer_vacante(FakeProvider(), "Busco dev"))


# Modo demo: el recorrido completo funciona sin API key y el CV cita ids reales del perfil.
def test_modo_demo_recorre_todo(tmp_path):
    from scout.agent import ScoutAgent
    from scout.agent.hitl import ProposedAction, decision_for
    from scout.schemas import Preferencias
    from scout.sources import FixtureSource
    from scout.sources.detalle import FixtureDetalleFetcher

    agente = ScoutAgent(ScoutSettings(scout_data_dir=tmp_path, scout_offline=True), "demo",
                        provider=proveedor_demo(), sources=[FixtureSource()], fetcher=FixtureDetalleFetcher())
    agente.memory.guardar_perfil(perfil_demo())
    agente.memory.guardar_preferencias(Preferencias(modalidad=["remoto"], pais_residencia="AR"))

    r1 = agente.pedir("buscame algo de atención al cliente")
    assert r1.estado == "esperando_decision"
    aprobar = lambda r: decision_for(ProposedAction(**r.pendiente["accion"]), "approve", actor="usuario").model_dump()
    r2 = agente.responder(r1.run_id, aprobar(r1))
    assert r2.pendiente["tipo"] == "revisar_cv" and r2.pendiente["problemas_pendientes"] == []
    r3 = agente.responder(r1.run_id, aprobar(r2))
    assert r3.estado == "terminado"
    assert agente.repo.ultimo_cv("demo", r1.pendiente["vacante"]["id"], estado="final") is not None
