"""Adaptador de Himalayas: vacantes remotas de todo el mundo.

API pública, sin key: `GET /jobs/api/search?q=...&country=AR&sort=recent`.
Detalles verificados con una llamada real (noviembre 2026):
- Todas las vacantes son remotas; `locationRestrictions` dice desde qué países se puede
  trabajar (lista vacía = cualquier país).
- El sueldo puede venir por hora, por mes o por año (`salaryPeriod`) y en distintas
  monedas (`currency`).
- `seniority` es una lista (`Entry-level`, `Mid-level`, `Senior`, `Manager`, ...).
- Términos de uso: mostrar el link original y citar a Himalayas como fuente.
"""

from __future__ import annotations

import hashlib

import httpx

from ..schemas import Seniority, Vacante
from .base import (
    HttpSource,
    ResultadoFuente,
    consultar,
    desde_unix,
    detectar_idioma,
    html_a_texto,
    paises_a_iso,
    sueldo_mensual,
)

BASE_URL = "https://himalayas.app/jobs/api"

_SENIORITY: dict[str, Seniority] = {
    "entry-level": "junior",
    "mid-level": "semi_senior",
    "senior": "senior",
    "manager": "lead",
    "director": "lead",
    "executive": "lead",
}


def normalizar(item: dict) -> Vacante:
    """Traduce un ítem de Himalayas al formato común `Vacante`."""
    periodo = item.get("salaryPeriod")
    descripcion = html_a_texto(item.get("description")) or (item.get("excerpt") or "")
    seniorities = [
        _SENIORITY[valor.casefold()]
        for valor in (item.get("seniority") or [])
        if valor.casefold() in _SENIORITY
    ]
    sueldo_min = sueldo_mensual(item.get("minSalary"), periodo)
    sueldo_max = sueldo_mensual(item.get("maxSalary"), periodo)
    # La API a veces informa moneda sin monto: sin monto, la moneda no aporta nada.
    moneda = (item.get("currency") or item.get("salaryCurrency")) if (sueldo_min or sueldo_max) else None

    return Vacante(
        # El guid es una URL larga: se usa un hash corto y estable para no llenar el
        # contexto del modelo con ids (C10 p14). La URL completa queda en `url`.
        id=f"himalayas:{hashlib.sha256(item['guid'].encode('utf-8')).hexdigest()[:12]}",
        fuente="himalayas",
        url=item.get("applicationLink") or item.get("guid"),
        titulo=item["title"],
        empresa=item.get("companyName") or "Empresa no informada",
        descripcion=descripcion,
        modalidad="remoto",
        paises_elegibles=paises_a_iso(item.get("locationRestrictions") or []),
        sueldo_min=sueldo_min,
        sueldo_max=sueldo_max,
        moneda=moneda.upper() if moneda else None,
        # Si publica varios niveles, se toma el primero; el LLM ve la descripción completa.
        seniority=seniorities[0] if seniorities else None,
        idioma=detectar_idioma(descripcion),
        publicada_en=desde_unix(item.get("pubDate")),
    )


class HimalayasSource(HttpSource):
    """Fuente núcleo: sin key, remoto global, filtrada por el país del usuario."""

    nombre = "himalayas"
    idioma_consulta = "en"

    def __init__(
        self,
        client: httpx.Client | None = None,
        *,
        pais: str | None = None,
        timeout_s: float = 10.0,
    ):
        """Args:
            client: Cliente HTTP inyectable (los tests usan uno con transporte simulado).
            pais: Código ISO del país de residencia; la API filtra las vacantes
                elegibles desde ese país.
            timeout_s: Timeout por request.
        """
        super().__init__(client, timeout_s)
        self.pais = pais

    def buscar(self, consulta: str, *, max_resultados: int = 20) -> ResultadoFuente:
        """Busca vacantes remotas por texto libre. Nunca lanza excepciones."""
        params = {"q": consulta, "sort": "recent", "page": 1}
        if self.pais:
            params["country"] = self.pais

        def pedir():
            response = self.client.get(f"{BASE_URL}/search", params=params)
            response.raise_for_status()
            return response.json()

        return consultar(
            "himalayas",
            pedir,
            normalizar,
            # La API pagina de a 20; se recorta al máximo pedido.
            extraer_items=lambda payload: list(payload["jobs"])[:max_resultados],
        )
