"""Tool `buscar_vacantes`.

Consulta todas las fuentes configuradas, guarda las vacantes en el repo (deduplicando
entre fuentes) y aplica un **prefiltro determinístico barato** antes de gastar LLM: el
código descarta lo que tiene una regla clara (país no elegible, sin relación con el perfil
ni con lo que se buscó, vacante ya rechazada por el usuario) y deja al agente solo lo que vale la pena evaluar
("el control de ejecución sigue siendo responsabilidad del software").

Contrato de salida: una fuente caída deja el resultado `partial` y no corta a
las demás; si fallan todas, el resultado es `failed` con `error_code`. Nunca se reporta
"no hay vacantes" cuando en realidad no se pudo consultar.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Callable

from pydantic import BaseModel, Field

from .. import fit_policy
from ..schemas import Perfil, Preferencias, Vacante, slugify, utc_now
from ..sources import JobSource, ResultadoFuente
from ..memory.vacancy_repo import VacancyRepo
from .base import ExecutionContext, Tool, ToolResult

DESCRIPCION = (
    "Busca vacantes nuevas en las fuentes de empleo configuradas y devuelve los ids de las que "
    "vale la pena evaluar. Usar cuando el usuario pide buscar vacantes o hacer una búsqueda con "
    "filtros (palabras clave, últimos N días). No usar para evaluar una vacante ya conocida ni "
    "para traer el detalle de una sola vacante. `consulta` va en español; `consulta_en` es la "
    "misma búsqueda en inglés para las fuentes internacionales. Usar de 1 a 3 palabras clave (el "
    "rol o la habilidad principal): las fuentes devuelven solo las vacantes con todas las palabras, "
    "así que una frase larga da 0 resultados."
)

# Cantidad máxima de vacantes que pasan a evaluación por búsqueda. Las que quedan
# afuera se informan como `pendientes_ids`: el agente puede evaluarlas en un segundo lote.
MAX_PARA_EVALUAR = 10
# Cuántos ids pendientes se nombran en el texto que lee el agente (el resto va en la metadata).
MAX_PENDIENTES_EN_TEXTO = 20


class BuscarVacantesArgs(BaseModel):
    """Argumentos que propone el modelo."""

    consulta: str = Field(min_length=3, max_length=100, description="De 1 a 3 palabras clave, en español")
    consulta_en: str | None = Field(default=None, min_length=3, max_length=100,
                                    description="Las mismas palabras clave, en inglés")
    dias: int = Field(default=7, ge=1, le=30)
    max_resultados: int = Field(default=20, ge=1, le=50)


# Palabras de la consulta que no indican relación (aparecen en casi cualquier vacante).
_PALABRAS_VACIAS = {
    "para", "con", "del", "las", "los", "una", "uno", "que", "por", "sin", "mas", "algo",
    "busco", "buscame", "quiero", "trabajo", "empleo", "vacante", "vacantes", "puesto", "remoto",
    "presencial", "hibrido", "the", "and", "for", "with", "job", "jobs", "remote", "work",
}


def _alternar_fuentes(vacantes: list[Vacante]) -> list[Vacante]:
    """Intercala por fuente conservando el orden dentro de cada una: A1, B1, A2, B2, …"""
    por_fuente: dict[str, list[Vacante]] = {}
    for vacante in vacantes:
        por_fuente.setdefault(vacante.fuente, []).append(vacante)
    salida, colas = [], list(por_fuente.values())
    while any(colas):
        for cola in colas:
            if cola:
                salida.append(cola.pop(0))
    return salida


def _alternar_por_grupos(vacantes: list[Vacante], orden: dict[str, tuple]) -> list[Vacante]:
    """Alterna fuentes **dentro** de cada grupo (no evaluadas / ya evaluadas), sin mezclarlos.

    Así el orden por parecido se respeta en lo grueso y ninguna fuente acapara los lugares.
    """
    nuevas = [v for v in vacantes if not orden[v.id][0]]
    vistas = [v for v in vacantes if orden[v.id][0]]
    return _alternar_fuentes(nuevas) + _alternar_fuentes(vistas)


# Siglas de 2 letras que sí dicen algo del puesto. Las demás palabras de 1 o 2 letras ("de", "la",
# "en", "of") se ignoran porque no distinguen vacantes; estas sí: sin ellas, "ai engineer"
# quedaría reducido a "engineer".
_SIGLAS = {"ai", "ia", "ml", "ux", "ui", "qa", "bi", "hr", "rh", "pm", "cx", "go", "js", "ts"}


def _tokens(texto: str) -> set[str]:
    return {token for token in slugify(texto).split("_") if len(token) > 2 or token in _SIGLAS}


def palabras_de_la_consulta(*consultas: str | None) -> set[str]:
    """Palabras de la búsqueda en los dos idiomas: la intención del pedido.

    Evitan descartes falsos entre idiomas: un perfil de "atención al cliente" en español y
    una vacante de "customer support" en inglés se relacionan por `consulta_en`.
    """
    return {t for consulta in consultas if consulta for t in _tokens(consulta)} - _PALABRAS_VACIAS


def palabras_del_perfil(perfil: Perfil, prefs: Preferencias | None) -> set[str]:
    """Palabras que indican relación con el perfil: habilidades, herramientas y roles."""
    textos = [skill.nombre for skill in perfil.skills]
    textos += [tecnologia for exp in perfil.experiencias for tecnologia in exp.tecnologias]
    textos += [exp.rol for exp in perfil.experiencias]
    if prefs:
        textos += prefs.roles_buscados
    return {token for texto in textos for token in _tokens(texto)}


def puntaje_de_relevancia(vacante: Vacante, *, palabras_perfil: set[str], palabras_consulta: set[str]) -> int:
    """Qué tan parecida es la vacante a lo que se buscó y al perfil. Gratis y sin IA.

    Cuenta palabras en común. Lo que se pidió manda: cada palabra de la consulta en el título
    vale más que todas las del perfil juntas (si no, un perfil con muchas tecnologías le gana al
    pedido: "ai engineer" terminaría priorizando "Full-Stack Engineer (Java + TypeScript)").
    Después pesa el perfil en el título y, por último, la descripción. Solo ordena: no descarta
    nada ni reemplaza la evaluación del modelo, decide **cuáles se evalúan primero** cuando hay
    más de 10.
    """
    titulo = _tokens(vacante.titulo)
    descripcion = _tokens(vacante.descripcion)
    return (10 * len(palabras_consulta & titulo) + 2 * len(palabras_perfil & titulo)
            + len((palabras_consulta | palabras_perfil) & descripcion))


def motivo_de_descarte(
    vacante: Vacante,
    *,
    palabras_perfil: set[str],
    prefs: Preferencias | None,
    rechazada: bool,
) -> str | None:
    """Prefiltro determinístico. Devuelve el motivo si la vacante se descarta sin evaluar.

    Aplica las mismas restricciones duras que se aplican después de evaluar
    (`fit_policy.restricciones_violadas`: cerrada, modalidad, país, sueldo, sectores), pero
    antes de gastar una llamada al modelo: si ya se sabe que no cumple, evaluarla no cambia
    nada. Solo descarta con datos ciertos: un dato que falta (modalidad o sueldo no
    informados) no descarta; eso lo resuelve la evaluación como falta de información.
    """
    if rechazada:
        return "ya la rechazaste antes"
    violadas, _ = fit_policy.restricciones_violadas(vacante, prefs)
    if violadas:
        return "; ".join(violadas)
    if palabras_perfil and not (palabras_perfil & _tokens(f"{vacante.titulo} {vacante.descripcion}")):
        return "no tiene relación con tu perfil ni con lo que buscaste"
    return None


def _status_global(resultados: list[ResultadoFuente]) -> tuple[bool, str, str | None]:
    """Combina los resultados de las fuentes en un status único (fallas parciales)."""
    ok = [r for r in resultados if r.ok]
    if not ok:
        codigos = {r.error_code for r in resultados}
        return False, "failed", codigos.pop() if len(codigos) == 1 else "all_sources_failed"
    if len(ok) < len(resultados) or any(r.status == "partial" for r in ok):
        return True, "partial", None
    return True, "success", None


def crear_buscar_vacantes(
    *,
    user_id: str,
    sources: list[JobSource],
    repo: VacancyRepo,
    cargar_perfil: Callable[[], Perfil | None],
    cargar_preferencias: Callable[[], Preferencias | None],
    now: Callable[[], datetime] = utc_now,
) -> Tool:
    """Construye la tool para un usuario, con sus dependencias inyectadas.

    La tool se arma por sesión de usuario: el `user_id` sale del contexto confiable de
    la aplicación, nunca de los argumentos que propone el modelo.

    Args:
        user_id: Usuario dueño de la sesión.
        sources: Fuentes de vacantes activas.
        repo: Repo donde se guardan y deduplican las vacantes.
        cargar_perfil: Devuelve el perfil confirmado del usuario.
        cargar_preferencias: Devuelve las preferencias vigentes.
        now: Reloj inyectable (los tests fijan la fecha).

    Returns:
        `Tool` lista para registrar en el `ToolRegistry`.
    """

    def handler(args: dict) -> ToolResult:
        perfil = cargar_perfil()
        prefs = cargar_preferencias()

        resultados = []
        for source in sources:
            consulta = args["consulta"]
            if source.idioma_consulta == "en" and args.get("consulta_en"):
                consulta = args["consulta_en"]
            resultados.append(source.buscar(consulta, max_resultados=args["max_resultados"]))

        ok, status, error_code = _status_global(resultados)
        fuentes = [
            {
                "fuente": r.fuente,
                "status": r.status,
                "error_code": r.error_code,
                "cantidad": len(r.vacantes),
                "latency_ms": r.latency_ms,
            }
            for r in resultados
        ]
        if not ok:
            return ToolResult(
                ok=False,
                content="No se pudo consultar ninguna fuente de vacantes. Es un error, no significa que no haya vacantes.",
                metadata={"status": status, "error_code": error_code, "fuentes": fuentes},
            )

        desde = now() - timedelta(days=args["dias"])
        vacantes = [
            vacante
            for r in resultados
            for vacante in r.vacantes
            if vacante.publicada_en is None or vacante.publicada_en >= desde
        ]
        ids, nuevas = repo.guardar_vacantes(vacantes)

        palabras_perfil = palabras_del_perfil(perfil, prefs) if perfil else set()
        palabras_consulta = palabras_de_la_consulta(args["consulta"], args.get("consulta_en"))
        para_evaluar, descartadas = [], []
        for vacante in repo.obtener_vacantes(ids):
            motivo = motivo_de_descarte(
                vacante,
                palabras_perfil=palabras_perfil | palabras_consulta,
                prefs=prefs,
                rechazada=repo.fue_rechazada(user_id, vacante.id),
            )
            if motivo:
                descartadas.append({"vacante_id": vacante.id, "titulo": vacante.titulo, "motivo": motivo})
            else:
                para_evaluar.append(vacante)

        # Orden de evaluación (con más de 10, las más recientes no siempre son las más parecidas):
        #   1. primero las que todavía no se evaluaron (las ya vistas no se pierden: quedan en
        #      "vacantes evaluadas recientes" y se reutilizan sin costo si se vuelven a pedir);
        #   2. después las más parecidas a la consulta y al perfil;
        #   3. a igual parecido, las más recientes;
        # y alternando fuentes, para que una sola (Himalayas) no ocupe los 10 lugares y deje
        # afuera a otra (Get on Board, la de LatAm en español).
        minimo = datetime.min.replace(tzinfo=desde.tzinfo)

        def ya_evaluada(vacante: Vacante) -> bool:
            previa = repo.ultima_evaluacion(user_id, vacante.id)
            return previa is not None and previa.status != "ERROR"

        orden = {
            v.id: (ya_evaluada(v),
                   -puntaje_de_relevancia(v, palabras_perfil=palabras_perfil, palabras_consulta=palabras_consulta),
                   -(v.publicada_en or minimo).timestamp())
            for v in para_evaluar
        }
        para_evaluar = _alternar_por_grupos(sorted(para_evaluar, key=lambda v: orden[v.id]), orden)
        seleccion = [v.id for v in para_evaluar[:MAX_PARA_EVALUAR]]
        pendientes = [v.id for v in para_evaluar[MAX_PARA_EVALUAR:]]

        caidas = [f["fuente"] for f in fuentes if f["status"] == "failed"]
        resumen = (
            f"Encontré {len(ids)} vacantes ({nuevas} nuevas). Para evaluar: {len(seleccion)} "
            f"({', '.join(seleccion) or 'ninguna'}). Descartadas por filtro: {len(descartadas)}."
        )
        if pendientes:
            nombrados = pendientes[:MAX_PENDIENTES_EN_TEXTO]
            resumen += (
                f" Quedan {len(pendientes)} sin evaluar, que cumplen el filtro pero se parecen menos "
                f"(pendientes_ids: {', '.join(nombrados)}{', …' if len(pendientes) > len(nombrados) else ''})."
            )
        if caidas:
            resumen += f" Atención: no se pudo consultar {', '.join(caidas)}."
        palabras = max(len(args["consulta"].split()), len((args.get("consulta_en") or "").split()))
        if not ids and not caidas and palabras > 3:
            # Las fuentes buscan todas las palabras a la vez: con una frase larga no aparece nada.
            resumen += " Sin resultados: la consulta tiene muchas palabras; probá con 1 a 3 palabras clave."

        return ToolResult(
            ok=True,
            content=resumen,
            metadata={
                "status": status,
                "vacante_ids": seleccion,
                "pendientes": len(pendientes),
                "pendientes_ids": pendientes,
                "descartadas": descartadas,
                "fuentes": fuentes,
            },
        )

    def autorizar(context: ExecutionContext, args: dict) -> str | None:
        """La llamada es del dueño de la sesión y hay perfil contra el cual comparar."""
        if context.user_id != user_id:
            return "La sesión no corresponde a este usuario."
        if cargar_perfil() is None:
            return "Falta el perfil del usuario: primero tiene que cargar y confirmar su CV."
        return None

    return Tool(
        name="buscar_vacantes",
        description=DESCRIPCION,
        kind="read",
        fn=handler,
        args_model=BuscarVacantesArgs,
        timeout_s=40.0,
        authorize=autorizar,
    )
