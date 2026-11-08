"""Adaptadores de fuentes de vacantes detrás de un mismo contrato (`JobSource`).

Cada fuente traduce su JSON al formato común `Vacante` y nunca deja escapar
excepciones: devuelve un `ResultadoFuente` con `status` y `error_code`, para que
"la fuente falló" nunca se confunda con "no hay vacantes" (C13 p24, p33).
"""

from __future__ import annotations

from .base import JobSource, ResultadoFuente
from .fixture import FixtureSource
from .getonboard import GetOnBoardSource
from .himalayas import HimalayasSource

__all__ = [
    "FixtureSource",
    "GetOnBoardSource",
    "HimalayasSource",
    "JobSource",
    "ResultadoFuente",
    "crear_fuentes",
]


def crear_fuentes(settings, *, pais_residencia: str | None = None) -> list[JobSource]:
    """Arma la lista de fuentes según la configuración.

    - Modo offline: solo el fixture de vacantes ficticias (demo y tests sin internet).
    - Modo normal: las fuentes núcleo, Get on Board y Himalayas (sin key).
    Las fuentes opcionales (Remotive, Adzuna) se suman acá cuando estén implementadas.

    Args:
        settings: `ScoutSettings`.
        pais_residencia: Código ISO del usuario; Himalayas lo usa para filtrar.
    """
    if settings.scout_offline:
        return [FixtureSource()]
    return [GetOnBoardSource(), HimalayasSource(pais=pais_residencia)]
