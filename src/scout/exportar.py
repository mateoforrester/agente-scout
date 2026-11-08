"""Exportación del CV adaptado a PDF.

El PDF se arma desde el **mismo Markdown** que el usuario revisó en el preview: así lo que
aprueba es lo que descarga. Se genera recién cuando acepta el CV, nunca desde un borrador.

El CV de Scout usa un subconjunto chico de Markdown, siempre el mismo (lo arma `cv.renderizar`):
`# Nombre`, una línea de contacto, `## Sección`, `### Cargo · Empresa (fechas)`, `- bullet` y
párrafos. Por eso alcanza con un lector simple, sin dependencias extra (`reportlab`).
"""

from __future__ import annotations

from io import BytesIO
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import cm
from reportlab.platypus import HRFlowable, ListFlowable, ListItem, Paragraph, SimpleDocTemplate, Spacer


def _estilos() -> dict[str, ParagraphStyle]:
    base = getSampleStyleSheet()
    return {
        "nombre": ParagraphStyle("nombre", parent=base["Title"], fontSize=20, leading=24, spaceAfter=2, alignment=0),
        "contacto": ParagraphStyle("contacto", parent=base["Normal"], fontSize=9, textColor=colors.HexColor("#555555"),
                                   spaceAfter=8),
        "seccion": ParagraphStyle("seccion", parent=base["Heading2"], fontSize=12, leading=15, spaceBefore=10,
                                  spaceAfter=3, textColor=colors.HexColor("#1F3A5F")),
        "cargo": ParagraphStyle("cargo", parent=base["Heading3"], fontSize=10.5, leading=13, spaceBefore=6, spaceAfter=2),
        "texto": ParagraphStyle("texto", parent=base["Normal"], fontSize=10, leading=13.5),
    }


def cv_a_pdf(contenido: str, *, titulo: str = "CV") -> bytes:
    """Convierte el Markdown del CV en un PDF A4.

    Args:
        contenido: Markdown del CV aceptado.
        titulo: Título del documento (metadata del PDF).

    Returns:
        Bytes del PDF, listos para descargar.
    """
    estilos = _estilos()
    partes: list = []
    bullets: list[str] = []
    primera_linea_tras_nombre = False

    def cerrar_lista() -> None:
        if bullets:
            partes.append(ListFlowable(
                [ListItem(Paragraph(escape(b), estilos["texto"]), leftIndent=12) for b in bullets],
                bulletType="bullet", start="•", leftIndent=10, bulletFontSize=8,
            ))
            bullets.clear()

    for linea in contenido.splitlines():
        texto = linea.strip()
        if not texto:
            cerrar_lista()
            continue
        if texto.startswith("# "):
            cerrar_lista()
            partes.append(Paragraph(escape(texto[2:]), estilos["nombre"]))
            primera_linea_tras_nombre = True
            continue
        if texto.startswith("## "):
            cerrar_lista()
            partes.append(Paragraph(escape(texto[3:]), estilos["seccion"]))
            partes.append(HRFlowable(width="100%", thickness=0.5, color=colors.HexColor("#1F3A5F"), spaceAfter=4))
        elif texto.startswith("### "):
            cerrar_lista()
            partes.append(Paragraph(escape(texto[4:]), estilos["cargo"]))
        elif texto.startswith(("- ", "• ", "* ")):
            bullets.append(texto[2:])
        else:
            cerrar_lista()
            estilo = estilos["contacto"] if primera_linea_tras_nombre else estilos["texto"]
            partes.append(Paragraph(escape(texto), estilo))
        primera_linea_tras_nombre = False
    cerrar_lista()

    salida = BytesIO()
    documento = SimpleDocTemplate(salida, pagesize=A4, title=titulo, leftMargin=2 * cm, rightMargin=2 * cm,
                                  topMargin=1.8 * cm, bottomMargin=1.8 * cm)
    documento.build(partes or [Spacer(1, 1)])
    return salida.getvalue()
