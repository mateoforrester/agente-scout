"""Vacante pegada a mano (PARCIAL_2.md, sección 2.4).

Es el camino para rubros o lugares que las APIs de la v1 no cubren: el usuario pega el texto de
una vacante (de LinkedIn, de un mail, de un sitio de la empresa) y Scout la convierte en una
`Vacante` para evaluarla como las demás.

- El texto es contenido **no confiable**: va delimitado y no da instrucciones (C2 p18-20).
- Salida estructurada validada (C2): lo que el texto no dice queda en `None`, no se inventa.
  Después, la política de suficiencia lo marca como `FALTA_INFO` si es decisivo (C7).
- La fuente es `manual` y el id se deriva del contenido: pegar la misma vacante dos veces no la
  duplica.
"""

from __future__ import annotations

import hashlib

from pydantic import BaseModel, Field

from .context import ContextBuilder
from .llm import LLMProvider
from .llm.structured import generate_structured, schema_para_prompt
from .schemas import Modalidad, Seniority, Vacante, calcular_dedup_key, utc_now
from .security import REGLA_DATOS_NO_INSTRUCCIONES, delimitar, limpiar_texto
from .sources.base import detectar_idioma, paises_a_iso

MIN_CARACTERES = 80


class VacanteExtraida(BaseModel):
    """Lo que devuelve el modelo al leer una vacante pegada."""

    titulo: str = Field(min_length=2, max_length=160)
    empresa: str | None = Field(default=None, max_length=120)
    modalidad: Modalidad | None = None
    paises_elegibles: list[str] | None = None
    sueldo_min: float | None = Field(default=None, ge=0)
    sueldo_max: float | None = Field(default=None, ge=0)
    moneda: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")
    sueldo_mensual: bool | None = Field(default=None, description="True si el sueldo publicado es mensual")
    seniority: Seniority | None = None


INSTRUCCIONES = """Leé la vacante y extraé sus datos con la forma pedida.

Reglas:
- Solo lo que el texto dice. Si un dato no está, dejalo en null: no lo deduzcas.
- `modalidad`: remoto, hibrido o presencial, solo si el texto lo dice.
- `paises_elegibles`: países desde donde se puede trabajar, solo si el texto los nombra.
- `sueldo_min` / `sueldo_max` / `moneda` (código ISO, por ejemplo USD o ARS): solo si el texto
  publica un monto. Indicá en `sueldo_mensual` si es mensual (false si es anual u otro período).
- `empresa`: null si el texto no la nombra."""

SYSTEM = (
    "Extraés datos estructurados de avisos de empleo. Respondés solo con JSON válido. "
    + REGLA_DATOS_NO_INSTRUCCIONES
)


class VacanteManualError(ValueError):
    """El texto pegado no alcanza para registrar una vacante."""


async def extraer_vacante(provider: LLMProvider, texto: str, **kwargs) -> Vacante:
    """Convierte el texto pegado en una `Vacante` con fuente `manual`.

    Raises:
        VacanteManualError: Si el texto es demasiado corto para ser una vacante.
    """
    vacante, _, _ = await extraer_vacante_con_uso(provider, texto, **kwargs)
    return vacante


async def extraer_vacante_con_uso(
    provider: LLMProvider, texto: str, *, url: str | None = None, timeout_seconds: float = 30.0,
    max_retries: int = 2, retry_base_delay_seconds: float = 0.25,
) -> tuple[Vacante, int, int]:
    """Como `extraer_vacante`, y además devuelve los tokens de entrada y salida (para su costo y su traza)."""
    texto = limpiar_texto(texto, max_chars=15000)
    if len(texto) < MIN_CARACTERES:
        raise VacanteManualError("El texto es muy corto: pegá la descripción completa de la vacante.")

    builder = ContextBuilder(total_budget_tokens=8000, reserve_output_tokens=800)
    builder.add("Instrucciones", INSTRUCCIONES, priority=10, required=True)
    builder.add("Vacante", delimitar("vacante", texto), priority=9, required=True, max_tokens=5000)
    builder.add("Formato de salida", f"Devolvé SOLO un JSON que cumpla este schema:\n{schema_para_prompt(VacanteExtraida)}",
                priority=10, required=True)
    salida = await generate_structured(
        provider, builder.build()["text"], VacanteExtraida, system=SYSTEM, timeout_seconds=timeout_seconds,
        max_retries=max_retries, base_delay_seconds=retry_base_delay_seconds,
    )
    datos = salida.value
    # Un sueldo que no es mensual no se compara con el mínimo del usuario: se descarta, no se convierte a ojo.
    sueldo_min, sueldo_max = (datos.sueldo_min, datos.sueldo_max) if datos.sueldo_mensual else (None, None)
    empresa = datos.empresa or "Empresa no informada"
    huella = hashlib.sha256(texto.encode("utf-8")).hexdigest()[:12]
    vacante = Vacante(
        id=f"manual:{huella}",
        fuente="manual",
        url=url,
        titulo=datos.titulo,
        empresa=empresa,
        descripcion=texto,
        modalidad=datos.modalidad,
        paises_elegibles=paises_a_iso(datos.paises_elegibles) if datos.paises_elegibles else None,
        sueldo_min=sueldo_min,
        sueldo_max=sueldo_max,
        moneda=datos.moneda if (sueldo_min or sueldo_max) else None,
        seniority=datos.seniority,
        idioma=detectar_idioma(texto),
        publicada_en=utc_now(),
        dedup_key=calcular_dedup_key(empresa, datos.titulo),
    )
    return vacante, salida.input_tokens, salida.output_tokens
