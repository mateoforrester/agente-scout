"""Tool `proponer_adaptar_cv`: lo único que el agente puede hacer con el CV es proponerlo.

El modelo decide **qué** vacante vale la pena (decisión agéntica), pero no ejecuta nada:
esta tool registra la intención y el grafo pausa para que el usuario apruebe (HITL 1).
La ejecución real (`adaptar_cv`, tipo `draft`) solo ocurre después de la aprobación y de
pasar de nuevo por la policy (C11: "una aprobación autoriza una propuesta concreta").

El guard aplica reglas en código antes de molestar al usuario: no se propone una vacante
sin evaluar, cerrada, ya rechazada o que viola sus restricciones.
"""

from __future__ import annotations

from typing import Callable

from pydantic import BaseModel, Field

from ..schemas import Perfil, Preferencias, huella_candidato
from ..vacancy_repo import VacancyRepo
from .base import ExecutionContext, Tool, ToolResult

DESCRIPCION = (
    "Propone al usuario adaptar su CV para una vacante. El usuario tiene que aprobarlo antes de "
    "que se genere nada. Usar cuando una vacante evaluada tiene buen fit, no viola restricciones y "
    "vale la pena postularse. No usar para vacantes sin evaluar, descartadas o con datos "
    "decisivos faltantes. Proponer de a una vacante por llamada."
)


class ProponerAdaptarCVArgs(BaseModel):
    """Argumentos que propone el modelo."""

    vacante_id: str = Field(min_length=1)
    motivo: str = Field(min_length=10, max_length=500)


def crear_proponer_adaptar_cv(
    *,
    user_id: str,
    repo: VacancyRepo,
    cargar_preferencias: Callable[[], Preferencias | None] | None = None,
    cargar_perfil: Callable[[], Perfil | None] | None = None,
) -> Tool:
    """Construye la tool para un usuario.

    Args:
        cargar_preferencias, cargar_perfil: Si se pasan, una evaluación hecha con otro perfil u
            otras preferencias se considera vieja y no habilita la propuesta.
    """

    def handler(args: dict) -> ToolResult:
        evaluacion = repo.ultima_evaluacion(user_id, args["vacante_id"])
        return ToolResult(
            ok=True,
            content=f"Propuesta registrada para {args['vacante_id']}: queda esperando la aprobación del usuario.",
            metadata={
                "status": "success",
                "vacante_id": args["vacante_id"],
                "motivo": args["motivo"],
                "fit": evaluacion.evaluacion.fit if evaluacion and evaluacion.evaluacion else None,
            },
        )

    def autorizar(context: ExecutionContext, args: dict) -> str | None:
        """Reglas en código: solo se propone lo que realmente puede avanzar."""
        if context.user_id != user_id:
            return "La sesión no corresponde a este usuario."
        vacante_id = args["vacante_id"]
        vacante = repo.obtener_vacante(vacante_id)
        if vacante is None:
            return f"Vacante inexistente: {vacante_id}."
        if vacante.cerrada:
            return "La vacante ya no está publicada."
        if repo.fue_rechazada(user_id, vacante_id):
            return "El usuario ya rechazó esta vacante: no se vuelve a proponer."
        evaluacion = repo.ultima_evaluacion(user_id, vacante_id)
        if evaluacion is None or evaluacion.status in {"ERROR", "NO_EVALUABLE"}:
            return "La vacante no tiene una evaluación válida: primero evaluala con evaluar_fit."
        if cargar_preferencias is not None and cargar_perfil is not None and \
                evaluacion.candidato_hash != huella_candidato(cargar_perfil(), cargar_preferencias()):
            return ("La evaluación es de antes de que cambiaran tu perfil o tus preferencias: "
                    "volvé a evaluarla con evaluar_fit.")
        if evaluacion.restricciones_violadas:
            return "La vacante viola restricciones del usuario: " + "; ".join(evaluacion.restricciones_violadas)
        if evaluacion.recomendacion != "avanzar" and not context.pidio_adaptar:
            # Por iniciativa propia, el agente solo propone vacantes recomendadas: la skill lo pide y el
            # código lo garantiza (C9: la regla no depende de que el modelo la cumpla). Si el usuario
            # pidió adaptar el CV para esa vacante, la elección es suya y se respeta.
            return (f"Solo propongo por mi cuenta vacantes recomendadas (esta quedó en "
                    f"\"{evaluacion.recomendacion}\"). Si le interesa, el usuario puede pedirlo o usar el botón Adaptar CV.")
        return None

    return Tool(
        name="proponer_adaptar_cv",
        description=DESCRIPCION,
        kind="compute",
        fn=handler,
        args_model=ProponerAdaptarCVArgs,
        authorize=autorizar,
    )
