"""Contrato común de las fuentes y helpers de normalización.

El contrato sigue el patrón de adaptador de la Clase 13: la respuesta de cada integración
se normaliza a una forma estable `{ok, status, data, error_code, latency_ms}`, y el
resto del agente no conoce los detalles de cada API.
"""

from __future__ import annotations

from datetime import datetime, timezone
import html
import re
import time
from typing import Callable, Literal, Protocol

import httpx
import pycountry
from pydantic import BaseModel, Field, ValidationError

from ..schemas import WORLDWIDE, Fuente, Idioma, Vacante, slugify

StatusFuente = Literal["success", "partial", "failed"]
ErrorFuente = Literal["timeout", "rate_limited", "http_error", "invalid_schema", "unavailable"]


class ResultadoFuente(BaseModel):
    """Lo que devuelve una fuente: vacantes normalizadas o un error explícito.

    - `success`: respondió y todas las vacantes se pudieron normalizar.
    - `partial`: respondió, pero algunas vacantes vinieron con formato inválido.
    - `failed`: no se pudo consultar; `error_code` dice por qué.
    Cero resultados con `success` significa "no hay vacantes"; con `failed`, no se sabe.
    """

    fuente: Fuente
    ok: bool
    status: StatusFuente
    vacantes: list[Vacante] = Field(default_factory=list)
    descartadas: int = 0
    error_code: ErrorFuente | None = None
    error: str | None = None
    latency_ms: float = 0.0


class JobSource(Protocol):
    """Contrato de una fuente de vacantes. Sumar una fuente = sumar un adaptador."""

    nombre: Fuente
    # Idioma en el que conviene escribir la consulta para esta fuente.
    idioma_consulta: Idioma

    def buscar(self, consulta: str, *, max_resultados: int) -> ResultadoFuente:
        """Busca vacantes y las devuelve normalizadas. Nunca lanza excepciones."""
        ...

    def close(self) -> None:
        """Libera los recursos de red de la fuente."""
        ...


class HttpSource:
    """Base de las fuentes HTTP: maneja el ciclo de vida del cliente.

    Si el cliente se inyecta (tests), lo cierra quien lo creó; si lo crea la fuente,
    lo cierra la fuente. Se puede usar como context manager.
    """

    def __init__(self, client: httpx.Client | None, timeout_s: float):
        self._owns_client = client is None
        self.client = client or httpx.Client(timeout=timeout_s)

    def close(self) -> None:
        if self._owns_client:
            self.client.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc) -> None:
        self.close()


def consultar(
    fuente: Fuente,
    pedir: Callable[[], object],
    normalizar: Callable[[dict], Vacante],
    extraer_items: Callable[[object], list[dict]],
) -> ResultadoFuente:
    """Ejecuta una consulta HTTP y traduce cada falla a un `error_code` del contrato.

    Concentra en un solo lugar la tabla de fallas para que todos los
    adaptadores la apliquen igual.

    Args:
        fuente: Nombre de la fuente.
        pedir: Hace el request y devuelve el JSON ya parseado.
        normalizar: Convierte un ítem crudo en `Vacante`.
        extraer_items: Saca la lista de ítems del JSON de la fuente.

    Returns:
        `ResultadoFuente` con las vacantes o el error.
    """
    started = time.perf_counter()

    def resultado(**kwargs) -> ResultadoFuente:
        latency = round((time.perf_counter() - started) * 1000, 2)
        return ResultadoFuente(fuente=fuente, latency_ms=latency, **kwargs)

    try:
        payload = pedir()
    except httpx.TimeoutException as exc:
        return resultado(ok=False, status="failed", error_code="timeout", error=str(exc))
    except httpx.HTTPStatusError as exc:
        code = "rate_limited" if exc.response.status_code == 429 else "http_error"
        return resultado(
            ok=False, status="failed", error_code=code,
            error=f"HTTP {exc.response.status_code}",
        )
    except (httpx.HTTPError, ValueError) as exc:
        # ValueError cubre un cuerpo que no es JSON.
        return resultado(ok=False, status="failed", error_code="unavailable", error=str(exc))

    try:
        items = extraer_items(payload)
    except (KeyError, TypeError, AttributeError) as exc:
        return resultado(
            ok=False, status="failed", error_code="invalid_schema",
            error=f"Respuesta con forma inesperada: {exc}",
        )

    vacantes, descartadas = [], 0
    for item in items:
        try:
            vacantes.append(normalizar(item))
        except (ValidationError, KeyError, TypeError, ValueError):
            # Un ítem roto no invalida al resto: queda como resultado parcial.
            descartadas += 1

    status: StatusFuente = "partial" if descartadas else "success"
    return resultado(ok=True, status=status, vacantes=vacantes, descartadas=descartadas)


# ---------------------------------------------------------------------------
# Helpers de normalización
# ---------------------------------------------------------------------------

# Nombres en español que pycountry no reconoce.
_ALIAS_PAISES = {
    "brasil": "BR",
    "estados_unidos": "US",
    "espana": "ES",
    "reino_unido": "GB",
    "alemania": "DE",
    "francia": "FR",
    "italia": "IT",
    "paises_bajos": "NL",
    "peru": "PE",
    "mexico": "MX",
    "republica_dominicana": "DO",
    "panama": "PA",
}

# Marcas que las fuentes usan para "cualquier país".
_MARCAS_WORLDWIDE = {"remote", "remoto", "worldwide", "anywhere", "global"}


def pais_a_iso(nombre: str) -> str | None:
    """Convierte un nombre de país (inglés o español) a ISO-3166 alpha-2.

    Returns:
        Código como `"AR"`, `WORLDWIDE` si es una marca de "cualquier país", o `None`
        si no se reconoce (se descarta del listado, no se inventa un país).
    """
    slug = slugify(nombre)
    if slug in _MARCAS_WORLDWIDE:
        return WORLDWIDE
    if slug in _ALIAS_PAISES:
        return _ALIAS_PAISES[slug]
    try:
        return pycountry.countries.lookup(nombre.strip()).alpha_2
    except LookupError:
        sin_tildes = slug.replace("_", " ")
        try:
            return pycountry.countries.lookup(sin_tildes).alpha_2
        except LookupError:
            return None


def paises_a_iso(nombres: list[str] | None) -> list[str] | None:
    """Normaliza una lista de países; una lista vacía significa "cualquier país".

    Returns:
        Lista de códigos sin repetir, `[WORLDWIDE]` si no hay restricción, o `None`
        si la fuente no informó nada.
    """
    if nombres is None:
        return None
    if not nombres:
        return [WORLDWIDE]
    codigos: list[str] = []
    for nombre in nombres:
        codigo = pais_a_iso(nombre)
        if codigo == WORLDWIDE:
            return [WORLDWIDE]
        if codigo and codigo not in codigos:
            codigos.append(codigo)
    return codigos or None


# Factores para llevar cualquier período a sueldo bruto mensual.
_FACTOR_MENSUAL = {
    "monthly": 1.0,
    "month": 1.0,
    "annual": 1 / 12,
    "yearly": 1 / 12,
    "year": 1 / 12,
    "weekly": 52 / 12,
    "hourly": 160.0,  # supuesto: 40 h semanales
}


def sueldo_mensual(monto: float | None, periodo: str | None) -> float | None:
    """Lleva un monto publicado por hora, semana o año a su equivalente mensual.

    Returns:
        Monto mensual redondeado, o `None` si falta el monto o el período es desconocido.
    """
    if monto is None:
        return None
    factor = _FACTOR_MENSUAL.get((periodo or "").casefold())
    if factor is None:
        return None
    return round(float(monto) * factor, 2)


def html_a_texto(valor: str | None) -> str:
    """Convierte la descripción HTML de una vacante en texto plano legible."""
    if not valor:
        return ""
    # Estilos, scripts y dibujos no son texto del aviso: en una página completa ocupan miles de
    # caracteres antes del contenido.
    texto = re.sub(r"<(style|script|noscript|svg)\b.*?</\1\s*>", " ", valor, flags=re.IGNORECASE | re.DOTALL)
    texto = re.sub(r"<\s*(br|/p|/li|/h\d)\s*/?>", "\n", texto, flags=re.IGNORECASE)
    texto = re.sub(r"<[^>]+>", " ", texto)
    texto = html.unescape(texto)
    texto = re.sub(r"[ \t\xa0]+", " ", texto)
    lineas = (linea.strip() for linea in texto.splitlines())
    return "\n".join(linea for linea in lineas if linea)


_PALABRAS_ES = {"de", "la", "que", "el", "en", "los", "para", "con", "una", "del", "las", "experiencia", "buscamos"}
_PALABRAS_EN = {"the", "and", "to", "of", "with", "for", "you", "our", "we", "are", "experience", "will"}


def detectar_idioma(texto: str) -> Idioma | None:
    """Heurística liviana: compara palabras frecuentes de español e inglés.

    Alcanza para elegir en qué idioma generar el CV; si no hay señal clara, devuelve
    `None` y el agente decide (no se inventa un idioma).
    """
    palabras = re.findall(r"[a-záéíóúñ]+", texto.casefold())
    es = sum(1 for palabra in palabras if palabra in _PALABRAS_ES)
    en = sum(1 for palabra in palabras if palabra in _PALABRAS_EN)
    if es == en:
        return None
    return "es" if es > en else "en"


def desde_unix(valor: int | float | None) -> datetime | None:
    """Convierte un timestamp Unix (segundos) en `datetime` UTC."""
    if valor is None:
        return None
    return datetime.fromtimestamp(float(valor), tz=timezone.utc)
