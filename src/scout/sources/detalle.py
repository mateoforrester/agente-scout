"""Lectura del detalle completo de una vacante (página pública).

Lo usa `analizar_vacante_profundo` para buscar datos que la API no trajo. Sigue el mismo
contrato de errores que las fuentes (C13 p33): una página caída es un error con código,
y una página que responde 404/410 significa que la vacante ya no está publicada
(revalidar antes de actuar, C10 p19: "memory no es ground truth").
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Literal, Protocol

import httpx
from pydantic import BaseModel

from .base import html_a_texto

ErrorDetalle = Literal["vacante_cerrada", "timeout", "http_error", "unavailable", "sin_url"]

DEFAULT_FIXTURE = Path(__file__).resolve().parents[3] / "data" / "fixtures" / "detalles.json"


class DetalleVacante(BaseModel):
    """Texto completo de la página de una vacante, o el error de por qué no se pudo leer."""

    ok: bool
    texto: str = ""
    error_code: ErrorDetalle | None = None


class DetalleFetcher(Protocol):
    """Contrato para leer el detalle de una vacante."""

    def leer(self, vacante_id: str, url: str | None) -> DetalleVacante:
        """Devuelve el texto de la página. Nunca lanza excepciones."""
        ...


class HttpDetalleFetcher:
    """Lee la página pública de la vacante y la pasa a texto plano."""

    def __init__(self, client: httpx.Client | None = None, *, timeout_s: float = 10.0):
        self._owns_client = client is None
        self.client = client or httpx.Client(timeout=timeout_s, follow_redirects=True)

    def leer(self, vacante_id: str, url: str | None) -> DetalleVacante:
        if not url:
            return DetalleVacante(ok=False, error_code="sin_url")
        try:
            response = self.client.get(url)
        except httpx.TimeoutException:
            return DetalleVacante(ok=False, error_code="timeout")
        except httpx.HTTPError:
            return DetalleVacante(ok=False, error_code="unavailable")
        if response.status_code in (404, 410):
            return DetalleVacante(ok=False, error_code="vacante_cerrada")
        if response.status_code >= 400:
            return DetalleVacante(ok=False, error_code="http_error")
        return DetalleVacante(ok=True, texto=html_a_texto(response.text))

    def close(self) -> None:
        if self._owns_client:
            self.client.close()


class FixtureDetalleFetcher:
    """Detalles ficticios congelados (`data/fixtures/detalles.json`) para demo y tests."""

    def __init__(self, path: str | Path = DEFAULT_FIXTURE):
        self.detalles: dict[str, dict] = json.loads(Path(path).read_text("utf-8"))

    def leer(self, vacante_id: str, url: str | None) -> DetalleVacante:
        item = self.detalles.get(vacante_id)
        if item is None:
            return DetalleVacante(ok=False, error_code="unavailable")
        if item.get("cerrada"):
            return DetalleVacante(ok=False, error_code="vacante_cerrada")
        return DetalleVacante(ok=True, texto=item["texto"])

    def close(self) -> None:
        """No usa red."""
