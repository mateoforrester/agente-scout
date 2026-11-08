"""Tool `guardar_cv`: guarda como **final** el CV adaptado que el usuario aceptó.

Es el efecto del HITL 2 (revisar el CV). Pasa por el `ToolRegistry` como cualquier tool
(C9: "toda tool se ejecuta a través del registry") y después de la aprobación la policy
vuelve a autorizar (C11: aprobar → policy → ejecutar, nunca aprobar → ejecutar directo):

- `kind="local_write"`: escribe un resultado del usuario dentro de Scout. La policy exige
  `allow_drafts`, que solo se activa con aprobación humana: el modelo nunca la ve.
- No es idempotente (cada guardado es una versión): sin reintentos automáticos. El
  registro de acciones del grafo evita guardarlo dos veces ante un doble click.

El CV adaptado es un documento nuevo para esa vacante: el perfil y el CV original del
usuario no se modifican.
"""

from __future__ import annotations

from pydantic import BaseModel, Field

from ..schemas import CVAdaptado
from ..vacancy_repo import VacancyRepo
from .base import ExecutionContext, Tool, ToolResult

DESCRIPCION = (
    "Guarda como final el CV adaptado que el usuario aceptó en la revisión. La ejecuta la "
    "aplicación después de la aprobación humana; no está disponible para el agente."
)


class GuardarCVArgs(BaseModel):
    vacante_id: str = Field(min_length=1)
    contenido: str = Field(min_length=20)
    # Versión de la propuesta aprobada (cada edición del usuario la incrementa).
    version_propuesta: int = Field(ge=1)
    clave_accion: str | None = None


def crear_guardar_cv(*, user_id: str, repo: VacancyRepo) -> Tool:
    """Construye la tool para un usuario."""

    def handler(args: dict) -> ToolResult:
        borrador = repo.ultimo_cv(user_id, args["vacante_id"], estado="borrador")
        final = CVAdaptado(
            vacante_id=args["vacante_id"],
            contenido=args["contenido"],
            idioma=borrador.idioma,
            items_usados=borrador.items_usados,
            # Cada edición del usuario cuenta como una versión más sobre el borrador.
            version=borrador.version + args["version_propuesta"] - 1,
            clave_accion=args.get("clave_accion"),
        )
        repo.guardar_cv(user_id, final, estado="final")
        return ToolResult(
            ok=True,
            content=f"CV adaptado para {args['vacante_id']} guardado (versión {final.version}).",
            metadata={"status": "success", "vacante_id": args["vacante_id"], "cv_version": final.version},
        )

    def autorizar(context: ExecutionContext, args: dict) -> str | None:
        """Dueño de la sesión, vacante existente y un borrador generado para ella."""
        if context.user_id != user_id:
            return "La sesión no corresponde a este usuario."
        if repo.obtener_vacante(args["vacante_id"]) is None:
            return f"Vacante inexistente: {args['vacante_id']}."
        if repo.ultimo_cv(user_id, args["vacante_id"], estado="borrador") is None:
            return "No hay un borrador del CV para esta vacante: primero hay que generarlo."
        return None

    return Tool(
        name="guardar_cv",
        description=DESCRIPCION,
        kind="local_write",
        fn=handler,
        args_model=GuardarCVArgs,
        timeout_s=10.0,
        idempotent=False,
        authorize=autorizar,
    )
