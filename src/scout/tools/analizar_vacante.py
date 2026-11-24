"""Tool `analizar_vacante_profundo` (PARCIAL_2.md, sección 4.3).

Cuando `evaluar_fit` deja una vacante en `FALTA_INFO`, el agente puede decidir leer la
página completa para encontrar el dato que falta (sueldo, modalidad, países, seniority)
y después volver a evaluarla con esa evidencia nueva.

Controles:
- **Grounding** (C7 p13-14): el modelo tiene que citar el fragmento exacto donde
  encontró cada dato, y el código verifica que ese fragmento exista en la página. Un
  dato sin cita verificable se descarta: nunca se inventa.
- **Contenido no confiable**: la página va delimitada como dato (C2 p18-21).
- **Presupuesto**: un máximo de análisis por run (C9 p15).
- **Revalidación**: si la página responde que la vacante ya no existe, se marca cerrada.
- Solo completa campos vacíos: nunca pisa lo que informó la fuente.
"""

from __future__ import annotations

import asyncio

import re
from typing import Literal

from pydantic import BaseModel, Field

from ..llm import LLMError, LLMProvider
from ..llm.providers import correr_async
from ..llm.structured import generate_structured, schema_para_prompt
from ..schemas import DatoFaltante, Modalidad, Seniority, Vacante
from ..security import REGLA_DATOS_NO_INSTRUCCIONES, delimitar
from ..sources.base import paises_a_iso, sueldo_mensual
from ..sources.detalle import DetalleFetcher
from ..vacancy_repo import VacancyRepo
from .base import ExecutionContext, Tool, ToolResult, deadline_interno

DESCRIPCION = (
    "Lee la página completa de una vacante para encontrar datos que faltan (sueldo, modalidad, "
    "países elegibles, seniority). Usar cuando evaluar_fit dejó la vacante en FALTA_INFO y el "
    "dato faltante es decisivo; después volver a llamar a evaluar_fit con esa vacante. No usar "
    "sobre vacantes que ya tienen esos datos ni para buscar vacantes nuevas. No funciona con "
    "vacantes de Himalayas: su página no se puede leer y la descripción ya está completa."
)

# Fuentes cuya página pública no se puede leer de forma automática (Himalayas responde con
# un desafío anti-bots de Cloudflare). No se intenta saltear: su API ya trae la descripción
# completa, así que no hay más datos que buscar.
FUENTES_SIN_DETALLE = {"himalayas"}

# Leer una página (timeout HTTP propio) + una extracción con el modelo (PARCIAL_2.md §10).
TIMEOUT_S = 45.0

SYSTEM = (
    "Extraés datos puntuales de la página de una vacante. Respondés solo con JSON válido. "
    "Para cada dato que encuentres, copiá textual en `evidencia_*` el fragmento exacto de la "
    "página donde aparece. Si no aparece, dejalo vacío: no inventes. " + REGLA_DATOS_NO_INSTRUCCIONES
)


class AnalizarVacanteArgs(BaseModel):
    """Argumentos que propone el modelo."""

    vacante_id: str = Field(min_length=1)
    datos_buscados: list[Literal["sueldo", "modalidad", "paises", "seniority"]] = Field(min_length=1)


class DetalleExtraido(BaseModel):
    """Lo que devuelve el modelo: cada dato con su cita textual."""

    sueldo_min: float | None = Field(default=None, ge=0)
    sueldo_max: float | None = Field(default=None, ge=0)
    moneda: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")
    periodo_sueldo: Literal["hourly", "monthly", "annual"] | None = None
    evidencia_sueldo: str | None = None
    modalidad: Modalidad | None = None
    evidencia_modalidad: str | None = None
    paises_elegibles: list[str] | None = None
    evidencia_paises: str | None = None
    seniority: Seniority | None = None
    evidencia_seniority: str | None = None


def _normalizar(texto: str) -> str:
    return re.sub(r"\s+", " ", texto.casefold()).strip()


def cita_valida(evidencia: str | None, pagina: str) -> bool:
    """La cita tiene que aparecer textualmente en la página (validación de citas, C7)."""
    return bool(evidencia) and len(evidencia.strip()) >= 4 and _normalizar(evidencia) in _normalizar(pagina)


def aplicar_detalle(
    vacante: Vacante, extraido: DetalleExtraido, pagina: str, buscados: list[str]
) -> tuple[Vacante, list[DatoFaltante], list[str]]:
    """Completa solo los campos vacíos que tengan cita verificable.

    Returns:
        Tupla `(vacante_actualizada, encontrados, descartados_por_cita)`.
    """
    cambios: dict = {}
    encontrados: list[DatoFaltante] = []
    sin_cita: list[str] = []

    def aceptar(dato: DatoFaltante, evidencia: str | None, valores: dict) -> None:
        if dato not in buscados or not any(v is not None for v in valores.values()):
            return
        if not cita_valida(evidencia, pagina):
            sin_cita.append(dato)
            return
        cambios.update(valores)
        encontrados.append(dato)

    if vacante.sueldo_min is None and vacante.sueldo_max is None:
        periodo = extraido.periodo_sueldo or "monthly"
        aceptar("sueldo", extraido.evidencia_sueldo, {
            "sueldo_min": sueldo_mensual(extraido.sueldo_min, periodo),
            "sueldo_max": sueldo_mensual(extraido.sueldo_max, periodo),
            "moneda": extraido.moneda,
        })
    if vacante.modalidad is None:
        aceptar("modalidad", extraido.evidencia_modalidad, {"modalidad": extraido.modalidad})
    if vacante.paises_elegibles is None and extraido.paises_elegibles is not None:
        aceptar("paises", extraido.evidencia_paises, {"paises_elegibles": paises_a_iso(extraido.paises_elegibles)})
    if vacante.seniority is None:
        aceptar("seniority", extraido.evidencia_seniority, {"seniority": extraido.seniority})

    if cambios:
        cambios["campos_inferidos"] = sorted(set(vacante.campos_inferidos) | set(encontrados))
    return vacante.model_copy(update=cambios), encontrados, sin_cita


def crear_analizar_vacante(
    *,
    user_id: str,
    repo: VacancyRepo,
    provider: LLMProvider,
    fetcher: DetalleFetcher,
    timeout_seconds: float = 20.0,
    max_retries: int = 2,
    retry_base_delay_seconds: float = 0.25,
) -> Tool:
    """Construye la tool para un usuario, con sus dependencias inyectadas.

    Args:
        user_id: Usuario dueño de la sesión.
        repo: Repo de vacantes.
        provider: LLM (Gemini o fake).
        fetcher: Lector del detalle de la vacante (HTTP real o fixture).
        timeout_seconds: Timeout por llamada al modelo.
        max_retries: Reintentos ante errores transitorios.
        retry_base_delay_seconds: Espera base del backoff.
    """
    def handler(args: dict) -> ToolResult:
        vacante = repo.obtener_vacante(args["vacante_id"])
        detalle = fetcher.leer(vacante.id, vacante.url)

        if not detalle.ok:
            if detalle.error_code == "vacante_cerrada":
                repo.guardar_vacante(vacante.model_copy(update={"cerrada": True}))
                contenido = f"La vacante {vacante.id} ya no está publicada: no conviene avanzar con ella."
            else:
                contenido = f"No se pudo leer el detalle de {vacante.id} ({detalle.error_code}). Es un error, no falta de datos."
            return ToolResult(
                ok=False,
                content=contenido,
                metadata={"status": "failed", "error_code": detalle.error_code, "vacante_id": vacante.id},
            )

        prompt = (
            f"Datos buscados: {', '.join(args['datos_buscados'])}.\n\n"
            f"{delimitar('vacante', detalle.texto[:12000])}\n\n"
            f"Devolvé SOLO un JSON que cumpla este schema:\n{schema_para_prompt(DetalleExtraido)}"
        )
        try:
            salida = correr_async(asyncio.wait_for(generate_structured(
                provider,
                prompt,
                DetalleExtraido,
                system=SYSTEM,
                timeout_seconds=timeout_seconds,
                max_retries=max_retries,
                base_delay_seconds=retry_base_delay_seconds,
            ), timeout=deadline_interno(TIMEOUT_S)), provider)
        except TimeoutError:
            return ToolResult(
                ok=False,
                content=f"No se pudo analizar {vacante.id} a tiempo.",
                metadata={"status": "failed", "error_code": "timeout", "vacante_id": vacante.id},
            )
        except LLMError as exc:
            return ToolResult(
                ok=False,
                content=f"No se pudo analizar {vacante.id}: falla del modelo.",
                metadata={"status": "failed", "error_code": "llm_error", "error": str(exc)[:300]},
            )

        actualizada, encontrados, sin_cita = aplicar_detalle(
            vacante, salida.value, detalle.texto, args["datos_buscados"]
        )
        if encontrados:
            repo.guardar_vacante(actualizada)
        no_encontrados = [d for d in args["datos_buscados"] if d not in encontrados]

        partes = [f"Encontré: {', '.join(encontrados)}." if encontrados else "No encontré los datos buscados."]
        if no_encontrados:
            # Visto en la prueba real del 21/11: con un "no encontré" a secas, el modelo volvía a
            # analizar la misma vacante hasta el freno por falta de progreso. Se le dice qué significa.
            partes.append(
                f"La página tampoco publica: {', '.join(no_encontrados)}. Es un dato que la empresa no "
                f"informa: no vuelvas a analizar {vacante.id} para buscarlo; seguí con lo que tenés."
            )
        if sin_cita:
            partes.append(f"Descarté {', '.join(sin_cita)} porque la cita no aparece en la página.")
        if encontrados:
            partes.append("Volvé a evaluar la vacante con evaluar_fit para usar la información nueva.")

        return ToolResult(
            ok=True,
            content=" ".join(partes),
            metadata={
                "status": "success" if not no_encontrados else "partial",
                "vacante_id": vacante.id,
                "encontrados": encontrados,
                "no_encontrados": no_encontrados,
                "descartados_por_cita": sin_cita,
                "input_tokens": salida.input_tokens,
                "output_tokens": salida.output_tokens,
            },
        )

    def autorizar(context: ExecutionContext, args: dict) -> str | None:
        """Dueño de la sesión y vacante que se puede leer. Solo decide: no cuenta ni guarda nada.

        El tope de análisis por pedido es un límite del loop del agente y lo controla el
        grafo (`AgentDeps.max_analisis_profundos`), igual que el máximo de pasos (C9 p15).
        """
        if context.user_id != user_id:
            return "La sesión no corresponde a este usuario."
        vacante = repo.obtener_vacante(args["vacante_id"])
        if vacante is None:
            return f"Vacante inexistente: {args['vacante_id']}."
        if vacante.fuente in FUENTES_SIN_DETALLE:
            return (f"La página de {vacante.fuente} no se puede leer y su descripción ya está completa: "
                    "no hay más datos para buscar. Decidí con la evaluación que ya tenés.")
        return None

    return Tool(
        name="analizar_vacante_profundo",
        description=DESCRIPCION,
        kind="read",
        fn=handler,
        args_model=AnalizarVacanteArgs,
        timeout_s=TIMEOUT_S,
        authorize=autorizar,
    )
