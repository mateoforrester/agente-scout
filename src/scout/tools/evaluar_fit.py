"""Tool `evaluar_fit`.

Evalúa un lote de vacantes contra el perfil del candidato:
1. **Suficiencia antes del LLM**: una vacante sin descripción suficiente queda
   `NO_EVALUABLE` sin gastar una llamada.
2. **Contexto con presupuesto**: procedimiento y rúbrica leídos como recursos de la skill
   `busqueda-laboral` (la skill guía al agente; la tool lee sus recursos como datos) +
   perfil + preferencias + vacante delimitada como dato no confiable.
3. **Salida estructurada** validada y reparada una vez.
4. **Reglas en código**: restricciones duras, datos faltantes y recomendación.
5. El lote se evalúa en paralelo con un semáforo global.
6. **Reutilización decidida por el código**: si una vacante ya se evaluó con el mismo perfil,
   las mismas preferencias, los mismos datos de la vacante y la misma versión de la rúbrica y
   del prompt (`huella_evaluacion`), se reutiliza sin llamar al modelo. Si algo cambió, se
   evalúa de nuevo. No depende de que el agente decida qué saltear.

Un error del modelo queda como `ERROR` para esa vacante: nunca se reporta como "fit bajo".
"""

from __future__ import annotations

import asyncio
import json
from typing import Callable

from pydantic import BaseModel, Field, field_validator

from .. import fit_policy
from ..context import ContextBuilder
from ..llm import LLMError, LLMProvider
from ..llm.providers import correr_async
from ..llm.structured import generate_structured, schema_para_prompt
from ..schemas import EvaluacionFit, Perfil, Preferencias, ResultadoFit, Vacante, huella_candidato, huella_evaluacion
from ..security import REGLA_DATOS_NO_INSTRUCCIONES, delimitar, looks_like_instruction_injection
from ..skills_loader import SkillLoader
from ..memory.vacancy_repo import VacancyRepo
from .analizar_vacante import FUENTES_SIN_DETALLE
from .base import ExecutionContext, Tool, ToolResult, deadline_interno

SKILL = "busqueda-laboral"
PROMPT_VERSION = "evaluar_fit/v2"
# Un lote de hasta 10 vacantes con concurrencia 4 y reintentos.
TIMEOUT_S = 90.0

DESCRIPCION = (
    "Evalúa un lote de vacantes ya buscadas contra el perfil del candidato y devuelve, por "
    "vacante, status, fit, recomendación, restricciones violadas y datos faltantes. Usar después "
    "de buscar_vacantes o cuando el usuario pega una vacante, con los ids que devolvió la búsqueda. "
    "No usar para buscar vacantes nuevas. Si una vacante queda en FALTA_INFO, se puede profundizar "
    "con analizar_vacante_profundo y volver a evaluarla."
)

SYSTEM = (
    "Sos un evaluador de vacantes laborales de cualquier rubro. Respondés solo con JSON válido que "
    "cumple el schema pedido. " + REGLA_DATOS_NO_INSTRUCCIONES
)


class EvaluarFitArgs(BaseModel):
    """Argumentos que propone el modelo."""

    vacante_ids: list[str] = Field(min_length=1, max_length=10)

    @field_validator("vacante_ids")
    @classmethod
    def _limpiar_ids(cls, ids: list[str]) -> list[str]:
        """Tolera errores de tipeo del modelo: espacios, comas o comillas pegadas, y repetidos.

        Por ejemplo, `"himalayas:71869ae62098,"`. Solo se limpia la forma; un id que no existe se
        sigue rechazando en el guard.
        """
        limpios = [i.strip().strip(",;.\"'").strip() for i in ids]
        return list(dict.fromkeys(i for i in limpios if i))


def _perfil_para_prompt(perfil: Perfil) -> str:
    return json.dumps(perfil.para_prompt(), ensure_ascii=False)


def _preferencias_para_prompt(prefs: Preferencias | None) -> str:
    """Solo lo que el modelo necesita para puntuar el encaje.

    Modalidad, sueldo, país y sectores a evitar no se le pasan: esas restricciones las
    aplica el código, y mezclarlas en el puntaje las contaría dos veces.
    """
    if prefs is None:
        return "Sin preferencias declaradas."
    data = {
        "roles_buscados": prefs.roles_buscados,
        "seniority_buscado": prefs.seniority_buscado,
        "otras_restricciones": prefs.otras_restricciones,
    }
    return json.dumps(data, ensure_ascii=False)


def _vacante_para_prompt(vacante: Vacante) -> str:
    """Datos de la vacante, delimitados como contenido no confiable.

    Sueldo y países se incluyen solo para que el modelo no los reporte como faltantes:
    las restricciones sobre esos datos las aplica el código.
    """
    if vacante.sueldo_min or vacante.sueldo_max:
        sueldo = f"{vacante.sueldo_min or '?'}-{vacante.sueldo_max or '?'} {vacante.moneda or ''} mensual"
    else:
        sueldo = "no informado"
    paises = ", ".join(vacante.paises_elegibles) if vacante.paises_elegibles else "no informado"
    datos = (
        f"id: {vacante.id}\ntitulo: {vacante.titulo}\nempresa: {vacante.empresa}\n"
        f"modalidad: {vacante.modalidad or 'no informada'}\n"
        f"seniority: {vacante.seniority or 'no informado'}\n"
        f"sueldo: {sueldo}\npaises elegibles: {paises}\n\n{vacante.descripcion}"
    )
    return delimitar("vacante", datos)


def armar_prompt(vacante: Vacante, perfil: Perfil, prefs: Preferencias | None, procedimiento: str, rubrica: str) -> dict:
    """Arma el contexto con presupuesto por sección.

    Returns:
        El resultado de `ContextBuilder.build()`: texto y detalle de cada sección.
    """
    builder = ContextBuilder(total_budget_tokens=8000, reserve_output_tokens=1200)
    builder.add("Instrucciones", procedimiento, priority=10, required=True)
    builder.add("Rúbrica", rubrica, priority=9, required=True)
    builder.add("Perfil del candidato", _perfil_para_prompt(perfil), priority=8, required=True, max_tokens=2000)
    builder.add("Preferencias para el encaje", _preferencias_para_prompt(prefs), priority=7)
    builder.add("Vacante", _vacante_para_prompt(vacante), priority=8, required=True, max_tokens=2500)
    builder.add(
        "Formato de salida",
        f"Devolvé SOLO un JSON que cumpla este schema:\n{schema_para_prompt(EvaluacionFit)}",
        priority=10,
        required=True,
    )
    return builder.build()


def reutilizable(previa: ResultadoFit | None, huella: str) -> ResultadoFit | None:
    """La evaluación guardada, si evaluar de nuevo daría lo mismo (misma huella y sin error)."""
    if previa is not None and previa.huella == huella and previa.status != "ERROR":
        return previa
    return None


def cuantas_se_reutilizan(repo: VacancyRepo, user_id: str, vacante_ids: list[str], perfil: Perfil | None,
                          prefs: Preferencias | None, skills: SkillLoader) -> int:
    """Cuántas de esas vacantes ya tienen una evaluación vigente (se reutilizan sin llamar al modelo).

    Es la misma regla que aplica la tool; sirve para avisar en vivo cuántas se evalúan de verdad.
    """
    candidato = huella_candidato(perfil, prefs)
    version_skill = skills.version(SKILL)
    return sum(
        1 for vacante in repo.obtener_vacantes(vacante_ids)
        if reutilizable(repo.ultima_evaluacion(user_id, vacante.id),
                        huella_evaluacion(candidato, vacante, version_skill=version_skill,
                                          version_prompt=PROMPT_VERSION)) is not None
    )


def crear_evaluar_fit(
    *,
    user_id: str,
    repo: VacancyRepo,
    provider: LLMProvider,
    skills: SkillLoader,
    cargar_perfil: Callable[[], Perfil | None],
    cargar_preferencias: Callable[[], Preferencias | None],
    max_concurrency: int = 4,
    timeout_seconds: float = 20.0,
    max_retries: int = 2,
    retry_base_delay_seconds: float = 0.25,
    deadline_s: float | None = None,
) -> Tool:
    """Construye la tool para un usuario, con sus dependencias inyectadas.

    Args:
        user_id: Usuario dueño de la sesión.
        repo: Repo de vacantes y evaluaciones.
        provider: LLM (Gemini o fake).
        skills: Loader de skills (se leen los recursos de `busqueda-laboral`).
        cargar_perfil: Devuelve el perfil confirmado.
        cargar_preferencias: Devuelve las preferencias vigentes.
        max_concurrency: Evaluaciones simultáneas (límite global, no por vacante).
        timeout_seconds: Timeout por llamada al modelo.
        max_retries: Reintentos ante errores transitorios.
        retry_base_delay_seconds: Espera base del backoff.
        deadline_s: Corte interno del lote (por defecto, el timeout de la tool menos un margen).

    Returns:
        `Tool` lista para registrar.
    """

    async def evaluar_una(
        vacante: Vacante, perfil: Perfil, prefs: Preferencias | None, recursos: dict, semaforo
    ) -> tuple[ResultadoFit, int, int]:
        if not fit_policy.es_evaluable(vacante):
            return fit_policy.no_evaluable(vacante), 0, 0
        contexto = armar_prompt(vacante, perfil, prefs, recursos["procedimiento"], recursos["rubrica"])
        async with semaforo:
            try:
                salida = await generate_structured(
                    provider,
                    contexto["text"],
                    EvaluacionFit,
                    system=SYSTEM,
                    timeout_seconds=timeout_seconds,
                    max_retries=max_retries,
                    base_delay_seconds=retry_base_delay_seconds,
                )
            except LLMError as exc:
                return fit_policy.error(vacante, f"{type(exc).__name__}: {exc}"[:300]), 0, 0
        resultado = fit_policy.decidir(
            vacante,
            prefs,
            salida.value,
            sospecha_inyeccion=looks_like_instruction_injection(vacante.descripcion),
            version_skill=recursos["version"],
            version_prompt=PROMPT_VERSION,
        )
        return resultado, salida.input_tokens, salida.output_tokens

    async def evaluar_lote(vacantes: list[Vacante], perfil: Perfil, prefs: Preferencias | None):
        recursos = {
            "version": skills.version(SKILL),
            "procedimiento": skills.load_resource(SKILL, "references/evaluar-vacante.md"),
            "rubrica": skills.load_resource(SKILL, "references/rubrica-fit.md"),
        }
        semaforo = asyncio.Semaphore(max_concurrency)
        tareas = [asyncio.create_task(evaluar_una(v, perfil, prefs, recursos, semaforo)) for v in vacantes]
        # Cancelación cooperativa: al vencer el corte, lo que no terminó se cancela (no queda
        # corriendo de fondo) y esas vacantes quedan en ERROR por timeout, nunca como "fit bajo".
        _, pendientes = await asyncio.wait(tareas, timeout=deadline_s or deadline_interno(TIMEOUT_S))
        for tarea in pendientes:
            tarea.cancel()
        await asyncio.gather(*pendientes, return_exceptions=True)
        return [
            tarea.result() if tarea not in pendientes
            else (fit_policy.error(vacante, "timeout: no se terminó de evaluar a tiempo"), 0, 0)
            for vacante, tarea in zip(vacantes, tareas)
        ]

    def handler(args: dict) -> ToolResult:
        perfil = cargar_perfil()
        prefs = cargar_preferencias()
        vacantes = repo.obtener_vacantes(args["vacante_ids"])
        candidato = huella_candidato(perfil, prefs)
        version_skill = skills.version(SKILL)

        huellas, reutilizables = {}, {}
        for vacante in vacantes:
            huellas[vacante.id] = huella_evaluacion(candidato, vacante, version_skill=version_skill,
                                                    version_prompt=PROMPT_VERSION)
            previa = reutilizable(repo.ultima_evaluacion(user_id, vacante.id), huellas[vacante.id])
            if previa is not None:
                reutilizables[vacante.id] = previa
        nuevas = [v for v in vacantes if v.id not in reutilizables]
        evaluadas_nuevas = iter(correr_async(evaluar_lote(nuevas, perfil, prefs), provider) if nuevas else [])
        evaluadas = [
            (reutilizables[v.id], 0, 0, True) if v.id in reutilizables else (*next(evaluadas_nuevas), False)
            for v in vacantes
        ]

        lineas, resumen = [], []
        tokens_in = tokens_out = 0
        titulos = {v.id: f"{v.titulo} · {v.empresa}" for v in vacantes}
        sin_detalle = {v.id for v in vacantes if v.fuente in FUENTES_SIN_DETALLE}
        for resultado, t_in, t_out, reutilizada in evaluadas:
            if not reutilizada:
                resultado = resultado.model_copy(update={"candidato_hash": candidato,
                                                         "huella": huellas[resultado.vacante_id]})
                repo.guardar_evaluacion(user_id, resultado)
            tokens_in, tokens_out = tokens_in + t_in, tokens_out + t_out
            fit = resultado.evaluacion.fit if resultado.evaluacion else None
            detalle = "; ".join(
                resultado.restricciones_violadas
                + [f"falta {d}" for d in resultado.falta_info]
                + [f"aviso: {a}" for a in resultado.advertencias]
                # Para que el agente no intente profundizar algo que no se puede leer.
                + (["no se puede profundizar: la fuente no deja leer la página"]
                   if resultado.falta_info and resultado.vacante_id in sin_detalle else [])
            )
            lineas.append(
                f"- {resultado.vacante_id} ({titulos.get(resultado.vacante_id, '')}): {resultado.status}, "
                f"fit {fit if fit is not None else '-'}, {resultado.recomendacion}"
                + (f" ({detalle})" if detalle else "")
                + (" [ya evaluada, sin cambios]" if reutilizada else "")
            )
            resumen.append({
                "vacante_id": resultado.vacante_id,
                "status": resultado.status,
                "fit": fit,
                "recomendacion": resultado.recomendacion,
                "restricciones_violadas": resultado.restricciones_violadas,
                "falta_info": resultado.falta_info,
                "reutilizada": reutilizada,
            })

        errores = sum(1 for r in resumen if r["status"] == "ERROR")
        status = "failed" if errores == len(resumen) else "partial" if errores else "success"
        return ToolResult(
            ok=status != "failed",
            content=f"Evalué {len(resumen)} vacantes:\n" + "\n".join(lineas),
            metadata={
                "status": status,
                "error_code": "llm_error" if status == "failed" else None,
                "resultados": resumen,
                "reutilizadas": len(reutilizables),
                "input_tokens": tokens_in,
                "output_tokens": tokens_out,
            },
        )

    def autorizar(context: ExecutionContext, args: dict) -> str | None:
        """Re-autorización de la llamada concreta: dueño, perfil y vacantes existentes."""
        if context.user_id != user_id:
            return "La sesión no corresponde a este usuario."
        if cargar_perfil() is None:
            return "Falta el perfil del usuario: primero tiene que cargar y confirmar su CV."
        inexistentes = [vid for vid in args["vacante_ids"] if not repo.existe(vid)]
        if inexistentes:
            return f"Vacantes inexistentes: {', '.join(inexistentes)}. Usá los ids que devolvió buscar_vacantes."
        return None

    return Tool(
        name="evaluar_fit",
        description=DESCRIPCION,
        kind="compute",
        fn=handler,
        args_model=EvaluarFitArgs,
        timeout_s=TIMEOUT_S,
        authorize=autorizar,
    )
