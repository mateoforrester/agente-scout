"""Genera el CV ficticio de ejemplo (`data/fixtures/cv_ficticio.docx`).

Sirve para la demo offline, el onboarding y los tests de datos personales. Es una persona
**inventada**: nombre, DNI, teléfono, email y empresas son ficticios (C5 p31: nunca datos
reales de terceros). El DNI usa el rango 99.xxx.xxx y el teléfono el prefijo 5555, que no
corresponden a personas reales; el email usa el dominio reservado `example.com`.

El perfil es de atención al cliente (no tech) a propósito, para mostrar que Scout sirve
para cualquier rubro.

Uso:
    python scripts/crear_cv_ficticio.py

La versión PDF se agrega cuando se elija la librería de PDF de la interfaz (F7).
"""

from __future__ import annotations

from pathlib import Path

from docx import Document

SALIDA = Path(__file__).resolve().parents[1] / "data" / "fixtures" / "cv_ficticio.docx"

CV = {
    "nombre": "Valeria Ficticia Rinaldi",
    "datos_personales": [
        "DNI: 99.123.456",
        "Fecha de nacimiento: 14/03/1995",
        "Teléfono: +54 11 5555-0142",
        "Email: valeria.rinaldi@example.com",
        "Dirección: Av. Inventada 1234, CABA",
        "LinkedIn: linkedin.com/in/valeria-ficticia",
    ],
    "resumen": (
        "Profesional de atención al cliente con 4 años de experiencia en canales telefónicos, "
        "chat y mail. Registro de reclamos y seguimiento hasta su resolución."
    ),
    "experiencias": [
        {
            "rol": "Operadora de atención al cliente",
            "empresa": "Contacto Sur",
            "periodo": "2022-03 – actual",
            "bullets": [
                "Atendí consultas de clientes por teléfono y chat",
                "Registré reclamos en el CRM y hice el seguimiento hasta resolverlos",
                "Participé en la capacitación de dos operadoras nuevas",
            ],
        },
        {
            "rol": "Recepcionista",
            "empresa": "Hotel Los Álamos",
            "periodo": "2020-01 – 2022-02",
            "bullets": [
                "Atendí a huéspedes en recepción y por mail, en español e inglés",
                "Gestioné reservas y cobros",
            ],
        },
    ],
    "educacion": ["Técnica Superior en Turismo · Instituto Ficticio de Formación (2019)"],
    "habilidades": ["Atención telefónica", "Chat y mail", "CRM", "Excel básico", "Redacción"],
    "idiomas": ["Español (nativo)", "Inglés (avanzado)"],
}


def crear_docx(cv: dict, salida: Path) -> Path:
    """Escribe el CV en un `.docx` con una estructura típica (título, secciones, bullets)."""
    doc = Document()
    doc.add_heading(cv["nombre"], level=0)
    for dato in cv["datos_personales"]:
        doc.add_paragraph(dato)

    doc.add_heading("Perfil", level=1)
    doc.add_paragraph(cv["resumen"])

    doc.add_heading("Experiencia laboral", level=1)
    for exp in cv["experiencias"]:
        doc.add_heading(f"{exp['rol']} — {exp['empresa']} ({exp['periodo']})", level=2)
        for bullet in exp["bullets"]:
            doc.add_paragraph(bullet, style="List Bullet")

    doc.add_heading("Educación", level=1)
    for item in cv["educacion"]:
        doc.add_paragraph(item)

    doc.add_heading("Habilidades", level=1)
    doc.add_paragraph(" · ".join(cv["habilidades"]))

    doc.add_heading("Idiomas", level=1)
    for idioma in cv["idiomas"]:
        doc.add_paragraph(idioma, style="List Bullet")

    salida.parent.mkdir(parents=True, exist_ok=True)
    doc.save(salida)
    return salida


if __name__ == "__main__":
    print(f"CV ficticio generado en {crear_docx(CV, SALIDA)}")
