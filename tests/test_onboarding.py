import asyncio
import json
from pathlib import Path

import pytest
from pypdf import PdfWriter

from scout.llm import FakeProvider
from scout.onboarding import CVIlegibleError, extraer_perfil, leer_cv
from scout.pii import enmascarar

CV_FICTICIO = Path(__file__).resolve().parents[1] / "data" / "fixtures" / "cv_ficticio.docx"

EXTRAIDO = json.dumps({
    "nombre": "Valeria Ficticia Rinaldi",
    "resumen": "Profesional de atención al cliente con 4 años de experiencia.",
    "skills": [{"nombre": "Atención telefónica"}, {"nombre": "CRM"}],
    "experiencias": [{"empresa": "Contacto Sur", "rol": "Operadora de atención al cliente", "inicio": "2022-03",
                      "descripcion": "Atendí consultas de clientes por teléfono y chat."}],
    "idiomas": [{"idioma": "Inglés", "nivel": "Avanzado"}],
    "ciudad": "CABA",
})


# --- Máscara de datos personales ---

def test_enmascara_los_datos_personales_del_cv():
    resultado = enmascarar(leer_cv(CV_FICTICIO))
    for dato in ["99.123.456", "14/03/1995", "5555-0142", "valeria.rinaldi@example.com",
                 "Av. Inventada 1234", "linkedin.com/in/valeria-ficticia"]:
        assert dato not in resultado.texto
    assert {"dni", "fecha_nacimiento", "telefono", "email", "direccion", "linkedin"} <= set(resultado.conteo())
    # Lo que importa para el perfil queda intacto.
    assert "Operadora de atención al cliente — Contacto Sur (2022-03 – actual)" in resultado.texto


@pytest.mark.parametrize("texto, tipo", [
    ("CUIL: 27-99123456-3", "cuil"),
    ("Cel: 4567-8901", "telefono"),
    ("Celular +54 9 11 5555 0000", "telefono"),
    ("Nacida el 02-11-1990", "fecha_nacimiento"),
    ("Domicilio: Calle Falsa 123, Rosario", "direccion"),
])
def test_formatos_frecuentes(texto, tipo):
    assert tipo in enmascarar(texto).conteo()


# Un rango de años o un período no son un teléfono: no se pierde información del CV.
def test_no_confunde_fechas_con_telefonos():
    texto = "Recepcionista (2020-2022). Operadora 2022-03 – actual."
    assert enmascarar(texto).texto == texto


# --- Lectura del archivo ---

def test_lee_docx():
    assert "Contacto Sur" in leer_cv(CV_FICTICIO)


# Un PDF escaneado (sin texto) se rechaza con un mensaje para el usuario: no se inventa un perfil.
def test_pdf_sin_texto(tmp_path):
    path = tmp_path / "escaneado.pdf"
    writer = PdfWriter()
    writer.add_blank_page(width=595, height=842)
    with path.open("wb") as handle:
        writer.write(handle)
    with pytest.raises(CVIlegibleError, match="escaneado"):
        leer_cv(path)


def test_formato_no_soportado(tmp_path):
    path = tmp_path / "cv.odt"
    path.write_text("x", encoding="utf-8")
    with pytest.raises(CVIlegibleError, match="PDF o un DOCX"):
        leer_cv(path)


# --- Extracción ---

# El modelo nunca recibe los datos personales; el contacto lo arma el código y los ids también.
def test_extraccion_sin_datos_personales_en_el_prompt():
    provider = FakeProvider(responses=[EXTRAIDO])
    resultado = asyncio.run(extraer_perfil(provider, leer_cv(CV_FICTICIO), retry_base_delay_seconds=0))

    prompt = provider.calls[0]
    assert "99.123.456" not in prompt and "example.com" not in prompt and "5555" not in prompt
    assert "<cv>" in prompt and "[EMAIL]" in prompt

    perfil = resultado.perfil
    assert perfil.contacto.email == "valeria.rinaldi@example.com" and perfil.contacto.ciudad == "CABA"
    assert perfil.contacto.telefono == "+54 11 5555-0142"
    assert [s.id for s in perfil.skills] == ["skill_atencion_telefonica", "skill_crm"]
    assert perfil.experiencias[0].id == "exp_1"
    assert resultado.datos_personales_ocultados["dni"] == 1


# Un CV sin experiencias ni habilidades no falla: avisa para que el usuario las complete.
def test_extraccion_incompleta_avisa():
    provider = FakeProvider(responses=[json.dumps({"nombre": "X"})])
    resultado = asyncio.run(extraer_perfil(provider, "texto del cv " * 30, retry_base_delay_seconds=0))
    assert len(resultado.advertencias) == 2 and resultado.perfil.contacto is None


# Re-subir el CV no pisa el perfil confirmado en silencio: se muestran las diferencias (C10 p19).
def test_diferencias_al_resubir_el_cv():
    from scout.onboarding import diferencias_de_perfil
    from scout.schemas import Perfil

    actual = Perfil.con_ids({"seniority": "junior", "skills": [{"nombre": "Excel"}, {"nombre": "CRM"}],
                             "experiencias": [{"empresa": "Contacto Sur", "rol": "Operadora"}],
                             "idiomas": [{"idioma": "Inglés", "nivel": "B2"}]})
    nuevo = Perfil.con_ids({"seniority": "semi_senior", "skills": [{"nombre": "excel"}, {"nombre": "Zendesk"}],
                            "experiencias": [{"empresa": "Contacto Sur", "rol": "Operadora"},
                                             {"empresa": "Brightdesk", "rol": "Support Specialist"}],
                            "idiomas": [{"idioma": "Inglés", "nivel": "C1"}]})
    cambios = diferencias_de_perfil(actual, nuevo)
    assert "Nueva habilidad: Zendesk" in cambios and "Ya no aparece la habilidad: CRM" in cambios
    assert "Nueva experiencia: Support Specialist · Brightdesk" in cambios
    assert "Seniority: junior → semi_senior" in cambios
    assert not any("Excel" in c for c in cambios)  # mayúsculas distintas no son un cambio
    assert diferencias_de_perfil(actual, actual) == []
