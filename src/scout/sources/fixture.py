"""Fuente offline con vacantes ficticias congeladas (`data/fixtures/vacantes.json`).

Se usa en tests, en la demo sin internet (`SCOUT_OFFLINE=1`) y como base del dataset de
evaluación. Son datos inventados: nunca vacantes ni personas reales (C5 p31).

Fechas: el contenido está congelado, pero las fechas de publicación se corren para que la más
nueva sea de **ayer**, conservando la distancia entre ellas. Si no, el filtro de "últimos N días"
deja afuera todas las vacantes con el paso del tiempo y la demo deja de funcionar (bug real del
16/11). Un test que fija su propio reloj puede pedir las fechas originales (`fechas_relativas=False`).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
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

    def __init__(self, path: str | Path = DEFAULT_PATH, *, falla: str | None = None, fechas_relativas: bool = True):
        """Args:
            path: JSON con una lista de vacantes en formato `Vacante`.
            falla: Si se indica un `error_code`, simula una fuente caída (red team).
            fechas_relativas: Correr las fechas para que la más nueva sea de ayer.
        """
        self.path = Path(path)
        self.falla = falla
        self.fechas_relativas = fechas_relativas

    def _cargar(self) -> list[Vacante]:
        vacantes = [Vacante.model_validate(item) for item in json.loads(self.path.read_text("utf-8"))]
        fechas = [v.publicada_en for v in vacantes if v.publicada_en is not None]
        if not self.fechas_relativas or not fechas:
            return vacantes
        corrimiento = (datetime.now(timezone.utc) - timedelta(days=1)) - max(fechas)
        return [v.model_copy(update={"publicada_en": v.publicada_en + corrimiento}) if v.publicada_en else v
                for v in vacantes]

    def buscar(self, consulta: str, *, max_resultados: int = 20) -> ResultadoFuente:
        """Filtra las vacantes del fixture por palabras de la consulta."""
        if self.falla:
            return ResultadoFuente(
                fuente="fixture", ok=False, status="failed",
                error_code=self.falla, error="Falla simulada",
            )
        vacantes = self._cargar()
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
