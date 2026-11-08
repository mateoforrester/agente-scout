"""Fuente offline con vacantes ficticias congeladas (`data/fixtures/vacantes.json`).

Se usa en tests, en la demo sin internet (`SCOUT_OFFLINE=1`) y como base del dataset de
evaluación. Son datos inventados: nunca vacantes ni personas reales (C5 p31).
"""

from __future__ import annotations

import json
from pathlib import Path

from ..schemas import Vacante, slugify
from .base import ResultadoFuente

DEFAULT_PATH = Path(__file__).resolve().parents[3] / "data" / "fixtures" / "vacantes.json"


class FixtureSource:
    """Simula una fuente de vacantes leyendo un JSON local."""

    nombre = "fixture"
    idioma_consulta = "es"

    def close(self) -> None:
        """No usa red: no hay nada que liberar."""

    def __init__(self, path: str | Path = DEFAULT_PATH, *, falla: str | None = None):
        """Args:
            path: JSON con una lista de vacantes en formato `Vacante`.
            falla: Si se indica un `error_code`, simula una fuente caída (red team).
        """
        self.path = Path(path)
        self.falla = falla

    def buscar(self, consulta: str, *, max_resultados: int = 20) -> ResultadoFuente:
        """Filtra las vacantes del fixture por palabras de la consulta."""
        if self.falla:
            return ResultadoFuente(
                fuente="fixture", ok=False, status="failed",
                error_code=self.falla, error="Falla simulada",
            )
        vacantes = [Vacante.model_validate(item) for item in json.loads(self.path.read_text("utf-8"))]
        palabras = {palabra for palabra in slugify(consulta).split("_") if len(palabra) > 2}
        if palabras:
            vacantes = [
                vacante
                for vacante in vacantes
                if palabras & set(slugify(f"{vacante.titulo} {vacante.descripcion}").split("_"))
            ]
        return ResultadoFuente(
            fuente="fixture", ok=True, status="success", vacantes=vacantes[:max_resultados]
        )
