"""Del feedback sobre una vacante a una preferencia **propuesta** (C10 p17-19, pedido de Gabriel).

El feedback ("no me interesa: es presencial") es un episodio de esa vacante. Si el motivo parece
una regla general, Scout **propone** convertirlo en preferencia ("¿Evito vacantes presenciales
de ahora en más?"). Recién si el usuario confirma, se escribe con `source="user_feedback"`: el
Write Gate exige confirmación y una inferencia nunca se guarda sola.

La propuesta sale de reglas explícitas y no de un modelo: un motivo se convierte en preferencia
solo si menciona algo que se mapea claro a un campo (modalidad, sector o sueldo). Un motivo
puntual ("no me gusta la empresa") queda como episodio, sin generalizar. Es una decisión
propia: barata, predecible y testeable; lo que no se reconoce no se adivina.
"""

from __future__ import annotations

import math
import re
import unicodedata
from typing import Any

from pydantic import BaseModel

from .schemas import Feedback, Modalidad, Preferencias, Vacante

# Raíz de la palabra → modalidad (cubre "híbrida", "híbridos", "remota", "presenciales").
_MODALIDADES: dict[str, Modalidad] = {"presencial": "presencial", "hibrid": "hibrido", "remot": "remoto"}
_ETIQUETA = {"presencial": "presenciales", "hibrido": "híbridas", "remoto": "remotas"}
_PLATA = re.compile(r"\b(sueldo|salario|paga|pagan|pago|plata|remuneracion|cobra)\b")
_SECTOR = re.compile(r"\b(sector|rubro|industria)\b")


def _normalizar(texto: str) -> str:
    sin_tildes = "".join(c for c in unicodedata.normalize("NFD", texto) if unicodedata.category(c) != "Mn")
    return " ".join(sin_tildes.casefold().split())


class PreferenciaPropuesta(BaseModel):
    """Lo que Scout le propone al usuario a partir de un feedback."""

    campo: str
    valor: Any
    pregunta: str
    motivo_original: str


def proponer_preferencia(
    feedback: Feedback,
    vacante: Vacante,
    prefs: Preferencias | None,
    *,
    sector: str | None = None,
) -> PreferenciaPropuesta | None:
    """Arma la preferencia candidata que se le pregunta al usuario, o `None` si no hay regla general.

    Args:
        feedback: Reacción del usuario (solo se miran los negativos con motivo).
        vacante: La vacante del feedback (aporta modalidad y sueldo).
        prefs: Preferencias vigentes (para no proponer lo que ya está).
        sector: Sector de la empresa según la evaluación, si se conoce.
    """
    if feedback.interes or not feedback.motivo:
        return None
    motivo = _normalizar(feedback.motivo)
    prefs = prefs or Preferencias()

    # 1. Modalidad: "es presencial", "no quiero híbrido".
    for palabra, modalidad in _MODALIDADES.items():
        if palabra in motivo and (vacante.modalidad in (None, modalidad)):
            todas: list[Modalidad] = ["remoto", "hibrido", "presencial"]
            permitidas = [m for m in (prefs.modalidad or todas) if m != modalidad]
            if permitidas and permitidas != prefs.modalidad:
                return PreferenciaPropuesta(
                    campo="modalidad", valor=permitidas, motivo_original=feedback.motivo,
                    pregunta=f"¿Evito vacantes {_ETIQUETA[modalidad]} de ahora en más?",
                )

    # 2. Sector: "no quiero fintech", "no me interesa el rubro".
    if sector and (_normalizar(sector) in motivo or _SECTOR.search(motivo)):
        if _normalizar(sector) not in {_normalizar(s) for s in prefs.sectores_evitar}:
            return PreferenciaPropuesta(
                campo="sectores_evitar", valor=[*prefs.sectores_evitar, sector], motivo_original=feedback.motivo,
                pregunta=f"¿Evito vacantes del sector {sector} de ahora en más?",
            )

    # 3. Sueldo: "pagan poco". Se propone como mínimo un poco más que lo que ofrecía la vacante.
    tope = vacante.sueldo_max or vacante.sueldo_min
    if _PLATA.search(motivo) and tope and vacante.moneda:
        nuevo = math.ceil(tope * 1.1 / 100) * 100
        if prefs.sueldo_minimo is None or (prefs.moneda == vacante.moneda and nuevo > prefs.sueldo_minimo):
            return PreferenciaPropuesta(
                campo="sueldo", valor={"monto": nuevo, "moneda": vacante.moneda}, motivo_original=feedback.motivo,
                pregunta=f"¿Pongo tu sueldo mínimo en {nuevo:,.0f} {vacante.moneda}?".replace(",", "."),
            )
    return None


def confirmar_preferencia(memory, propuesta: PreferenciaPropuesta, *, valor: Any | None = None) -> str | None:
    """Escribe la preferencia **después** de que el usuario la confirmó (puede ajustar el valor).

    Returns:
        `memory_id` escrito, o `None` si el valor no cambió.
    """
    return memory.actualizar_preferencia(
        propuesta.campo, propuesta.valor if valor is None else valor, source="user_feedback"
    )
