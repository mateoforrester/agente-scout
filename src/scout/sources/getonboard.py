"""Adaptador de Get on Board: vacantes tech de Latinoamérica, mayormente en español.

API pública, sin key: `GET /api/v0/search/jobs?query=...&expand=["company"]`.
Detalles verificados con una llamada real (noviembre 2026):
- Los sueldos son brutos mensuales en USD (así los publica el sitio).
- `remote_modality`: `fully_remote`, `remote_local`, `hybrid`, `no_remote`.
- `countries` viene por nombre; `["Remote"]` significa cualquier país.
- `seniority` viene como id (se traduce con la tabla de `/api/v0/seniorities`).
- La descripción viene en HTML, partida en varias secciones.
"""

from __future__ import annotations

import httpx

from ..schemas import Modalidad, Seniority, Vacante
from .base import HttpSource, ResultadoFuente, consultar, desde_unix, detectar_idioma, html_a_texto, paises_a_iso

BASE_URL = "https://www.getonbrd.com/api/v0"

_MODALIDAD: dict[str, Modalidad] = {
    "fully_remote": "remoto",
    "remote_local": "remoto",
    "hybrid": "hibrido",
    "no_remote": "presencial",
}

# Tabla de /api/v0/seniorities.
_SENIORITY: dict[str, Seniority] = {
    "1": "trainee",
    "2": "junior",
    "3": "semi_senior",
    "4": "senior",
    "5": "lead",
}

_SECCIONES = [
    "description_headline",
    "description",
    "functions_headline",
    "functions",
    "desirable_headline",
    "desirable",
    "benefits",
]


def normalizar(item: dict) -> Vacante:
    """Traduce un ítem de Get on Board al formato común `Vacante`."""
    attrs = item["attributes"]
    empresa = (
        attrs.get("company", {}).get("data", {}).get("attributes", {}).get("name")
        or "Empresa no informada"
    )
    seniority_id = str(attrs.get("seniority", {}).get("data", {}).get("id", ""))
    lang = attrs.get("lang")
    descripcion = "\n".join(
        texto for texto in (html_a_texto(attrs.get(seccion)) for seccion in _SECCIONES) if texto
    )

    return Vacante(
        id=f"getonboard:{item['id']}",
        fuente="getonboard",
        url=item.get("links", {}).get("public_url"),
        titulo=attrs["title"],
        empresa=empresa,
        descripcion=descripcion,
        modalidad=_MODALIDAD.get(attrs.get("remote_modality")),
        paises_elegibles=paises_a_iso(attrs.get("countries")),
        sueldo_min=attrs.get("min_salary"),
        sueldo_max=attrs.get("max_salary"),
        moneda="USD" if attrs.get("min_salary") or attrs.get("max_salary") else None,
        seniority=_SENIORITY.get(seniority_id),
        idioma=lang if lang in {"es", "en"} else detectar_idioma(descripcion),
        publicada_en=desde_unix(attrs.get("published_at")),
    )


class GetOnBoardSource(HttpSource):
    """Fuente núcleo: sin key, siempre disponible para la demo."""

    nombre = "getonboard"
    idioma_consulta = "es"

    def __init__(self, client: httpx.Client | None = None, *, timeout_s: float = 10.0):
        """Args:
            client: Cliente HTTP inyectable (los tests usan uno con transporte simulado).
            timeout_s: Timeout por request.
        """
        super().__init__(client, timeout_s)

    def buscar(self, consulta: str, *, max_resultados: int = 20) -> ResultadoFuente:
        """Busca vacantes por texto libre. Nunca lanza excepciones."""

        def pedir():
            response = self.client.get(
                f"{BASE_URL}/search/jobs",
                params={
                    "query": consulta,
                    "per_page": min(max_resultados, 100),
                    "page": 1,
                    "expand": '["company"]',
                },
            )
            response.raise_for_status()
            return response.json()

        return consultar(
            "getonboard",
            pedir,
            normalizar,
            extraer_items=lambda payload: list(payload["data"]),
        )
