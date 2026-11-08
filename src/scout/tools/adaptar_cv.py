"""Tool `adaptar_cv` (PARCIAL_2.md, secciones 4.4 y 8).

Es de tipo `draft`: genera un documento a nombre del usuario, así que la `ToolPolicy` la
oculta y la bloquea mientras el contexto no tenga `allow_drafts=True`. Ese permiso solo lo
da el grafo después de la aprobación humana (HITL 1) o ante un pedido explícito del
usuario. El modelo nunca puede ejecutarla por su cuenta: lo máximo que puede hacer es
proponerla (C11 p9-10).

El resultado queda guardado como **borrador**: pasa a versión final recién cuando el
usuario lo acepta en la revisión (HITL 2).

El CV adaptado es un documento nuevo para esa vacante, con sus propias versiones: el
perfil confirmado y el CV original del usuario nunca se modifican.
"""

from __future__ import annotations

import asyncio

from typing import Callable

from pydantic import BaseModel, Field

from ..cv import adaptar_cv
from ..llm import LLMError, LLMProvider
from ..llm.providers import correr_async
from ..schemas import Perfil
from ..skills_loader import SkillLoader
from ..vacancy_repo import VacancyRepo
from .base import ExecutionContext, Tool, ToolResult, deadline_interno

DESCRIPCION = (
    "Genera un borrador del CV del usuario adaptado a una vacante. Solo se ejecuta con aprobación "
    "del usuario. No usar para evaluar vacantes."
)


class AdaptarCVArgs(BaseModel):
    """Argumentos de la acción aprobada."""

    vacante_id: str = Field(min_length=1)
    # Clave de la acción aprobada (la pone la aplicación; el modelo nunca ve esta tool).
    clave_accion: str | None = None


# Hasta 3 vueltas de generador + revisor, con reintentos (PARCIAL_2.md §10).
TIMEOUT_S = 150.0


def crear_adaptar_cv(
    *,
    user_id: str,
    repo: VacancyRepo,
    provider: LLMProvider,
    skills: SkillLoader,
    cargar_perfil: Callable[[], Perfil | None],
    max_vueltas: int = 2,
    timeout_seconds: float = 30.0,
    max_retries: int = 2,
    retry_base_delay_seconds: float = 0.25,
    deadline_s: float | None = None,
) -> Tool:
    """Construye la tool para un usuario, con sus dependencias inyectadas.

    Args:
        deadline_s: Corte interno (por defecto, el timeout de la tool menos un margen). Si
            vence, la generación se cancela y no se guarda ningún borrador.
    """

    def handler(args: dict) -> ToolResult:
        vacante = repo.obtener_vacante(args["vacante_id"])
        try:
            # Cancelación cooperativa: si vence el corte, la generación se cancela en el próximo
            # await y el borrador nunca se guarda (no queda un CV "fantasma").
            resultado = correr_async(asyncio.wait_for(adaptar_cv(
                provider,
                skills,
                cargar_perfil(),
                vacante,
                max_vueltas=max_vueltas,
                timeout_seconds=timeout_seconds,
                max_retries=max_retries,
                retry_base_delay_seconds=retry_base_delay_seconds,
            ), timeout=deadline_s or deadline_interno(TIMEOUT_S)), provider)
        except TimeoutError:
            return ToolResult(
                ok=False,
                content="No se pudo generar el CV a tiempo: no se guardó ningún borrador.",
                metadata={"status": "failed", "error_code": "timeout"},
            )
        except LLMError as exc:
            return ToolResult(
                ok=False,
                content="No se pudo generar el CV: falla del modelo.",
                metadata={"status": "failed", "error_code": "llm_error", "error": str(exc)[:300]},
            )

        anterior = repo.ultimo_cv(user_id, vacante.id)
        cv = resultado.cv.model_copy(update={
            "version": (anterior.version + 1) if anterior else 1, "clave_accion": args.get("clave_accion"),
        })
        repo.guardar_cv(user_id, cv, estado="borrador")

        aviso = (
            f" Quedaron {len(resultado.problemas_pendientes)} problemas sin resolver para que los revises."
            if resultado.problemas_pendientes
            else ""
        )
        return ToolResult(
            ok=True,
            content=f"Borrador del CV para {vacante.id} listo (versión {cv.version}).{aviso}",
            metadata={
                "status": "success" if not resultado.problemas_pendientes else "partial",
                "vacante_id": vacante.id,
                "cv_version": cv.version,
                "problemas_pendientes": resultado.problemas_pendientes,
                "avisos": resultado.avisos,
                "sugerencias": resultado.sugerencias,
                "vueltas": resultado.vueltas,
                "historial_revision": resultado.historial,
                "input_tokens": resultado.input_tokens,
                "output_tokens": resultado.output_tokens,
            },
        )

    def autorizar(context: ExecutionContext, args: dict) -> str | None:
        """Re-autorización de la llamada concreta: dueño, perfil y vacante vigente."""
        if context.user_id != user_id:
            return "La sesión no corresponde a este usuario."
        if cargar_perfil() is None:
            return "Falta el perfil del usuario."
        vacante = repo.obtener_vacante(args["vacante_id"])
        if vacante is None:
            return f"Vacante inexistente: {args['vacante_id']}."
        if vacante.cerrada:
            return "La vacante ya no está publicada."
        return None

    return Tool(
        name="adaptar_cv",
        description=DESCRIPCION,
        kind="draft",
        fn=handler,
        args_model=AdaptarCVArgs,
        timeout_s=TIMEOUT_S,
        # No es idempotente (cada ejecución genera una versión nueva): sin reintentos automáticos.
        idempotent=False,
        authorize=autorizar,
    )
