"""Formato para la interfaz: números (`2.1k tokens`, `980 ms`, `USD 0,006`), hora local y el
encabezado HTML de las tarjetas de vacantes.

Funciones puras (sin Streamlit), para que toda la pantalla muestre los datos igual.
"""

from __future__ import annotations

from datetime import datetime
from html import escape


def cantidad(n: int, singular: str, plural: str) -> str:
    return f"{n} {singular if n == 1 else plural}"


def numero(valor: int | float | None) -> str:
    """Miles con punto, sin decimales de más: 1100000.0 → 1.100.000."""
    if valor is None:
        return "?"
    if abs(valor - round(valor)) < 0.005:
        return f"{round(valor):,}".replace(",", ".")
    # Con decimales: 1,234.5 → 1.234,50 (formato argentino).
    return f"{valor:,.2f}".replace(",", "_").replace(".", ",").replace("_", ".")


def tokens(n: int | float | None) -> str:
    if not n:
        return "0"
    n = int(n)
    return f"{n / 1000:.1f}k".replace(".0k", "k") if n >= 1000 else str(n)


def ms(valor: int | float | None) -> str:
    if valor is None:
        return "–"
    return f"{valor / 1000:.1f} s" if valor >= 1000 else f"{int(valor)} ms"


def usd(valor: float | None) -> str:
    if valor is None:
        return "USD –"
    texto = f"{valor:.4f}".rstrip("0").rstrip(".") if valor >= 0.0001 else ("0" if valor == 0 else f"{valor:.6f}")
    return f"USD {texto.replace('.', ',')}"


def segundos(valor: float | None) -> str:
    if valor is None:
        return "–"
    if valor < 1:
        return "<1 s"
    return f"{valor:.0f} s" if valor >= 10 else f"{valor:.1f} s".replace(".", ",")


MODALIDADES = {"remoto": "Remoto", "hibrido": "Híbrido", "presencial": "Presencial"}
# Recomendación → color de la insignia de la nota (verde, ámbar, rojo).
COLOR_RECOMENDACION = {"avanzar": "ok", "revisar": "atencion", "descartar": "no"}


def encabezado_tarjeta(vacante: dict, resultado: dict, ya_vista: bool = False) -> str:
    """HTML del encabezado de una tarjeta: nota, título, empresa, datos y avisos.

    Muestra lo mismo que el texto plano de antes; solo cambia el diseño. Título, empresa,
    restricciones y links vienen de las fuentes (no confiables): todo se escapa.
    """
    ev = resultado.get("evaluacion")
    nota = f"{ev['fit']}%" if ev else "–"
    color = COLOR_RECOMENDACION.get(resultado.get("recomendacion"), "neutro")
    if resultado.get("status") in ("NO_EVALUABLE", "ERROR"):
        color = "neutro"
    sueldo = (f"{numero(vacante.get('sueldo_min'))}–{numero(vacante.get('sueldo_max'))} "
              f"{vacante.get('moneda') or ''}".strip()
              if (vacante.get("sueldo_min") or vacante.get("sueldo_max")) else "sueldo no informado")
    datos = [MODALIDADES.get(vacante.get("modalidad"), "modalidad no informada"), sueldo]
    chips = "".join(f'<span class="sc-dato">{escape(d)}</span>' for d in datos)
    url = vacante.get("url") or ""
    if url.startswith(("http://", "https://")):
        chips += (f'<a class="sc-dato sc-link" href="{escape(url, quote=True)}" target="_blank" '
                  f'rel="noopener">ver en {escape(str(vacante.get("fuente", "")))} ↗</a>')
    if ya_vista:
        chips += '<span class="sc-dato sc-vista">ya la habías visto</span>'
    avisos = "".join(f'<span class="sc-aviso no">No cumple: {escape(str(r))}</span>'
                     for r in resultado.get("restricciones_violadas", []))
    avisos += "".join(f'<span class="sc-aviso atencion">Falta info: {escape(str(d))}</span>'
                      for d in resultado.get("falta_info", []))
    return (f'<div class="sc-tarjeta"><div class="sc-nota {color}">{nota}</div>'
            f'<div class="sc-cuerpo"><div class="sc-titulo">{escape(str(vacante.get("titulo", "")))}'
            f'<span class="sc-empresa"> · {escape(str(vacante.get("empresa", "")))}</span></div>'
            f'<div class="sc-datos">{chips}</div>'
            + (f'<div class="sc-avisos">{avisos}</div>' if avisos else "")
            + "</div></div>")


def detalle_evaluacion(evaluacion: dict) -> str:
    """HTML del detalle de una evaluación: la justificación (liviana) y fortalezas y gaps en listas.

    Lo escribe el modelo y puede repetir texto de la vacante: todo se escapa.
    """
    partes = []
    if evaluacion.get("justificacion"):
        partes.append(f'<p class="sc-justificacion">{escape(str(evaluacion["justificacion"]))}</p>')
    items = [("sc-fortaleza", "✓", f["texto"]) for f in evaluacion.get("fortalezas") or []]
    items += [("sc-gap", "△", g["texto"]) for g in evaluacion.get("gaps") or []]
    if items:
        partes.append('<ul class="sc-hallazgos">' + "".join(
            f'<li class="{estilo}"><span class="marca">{marca}</span>{escape(str(texto))}</li>'
            for estilo, marca, texto in items) + "</ul>")
    return "".join(partes)


def hora(iso: str | None) -> str:
    """Hora local (HH:MM:SS) de un instante ISO en UTC; si no se puede leer, lo que venga."""
    if not iso:
        return ""
    try:
        return datetime.fromisoformat(iso).astimezone().strftime("%H:%M:%S")
    except ValueError:
        return iso[11:19]
