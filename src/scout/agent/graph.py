"""Grafo del agente con LangGraph.

Estructura en tres etapas — preparación, ejecución y persistencia — envolviendo el Agent Loop,
con aprobaciones humanas que sobreviven a un reinicio (checkpoints):

    preparar → decidir ⇄ ejecutar_tool
                  └─ proponer → aprobar_intencion (interrupt)
                                  ├─ rechaza → rechazar_propuesta → decidir
                                  └─ aprueba → policy_intencion → generar_cv → revisar_cv (interrupt)
                                                                    ├─ acepta → guardar_cv → decidir
                                                                    ├─ edita → validar_edicion → revisar_cv
                                                                    └─ descarta → descartar_cv → decidir
    preparar → pedido_explicito (botón "Adaptar CV": cuenta como la aprobación) → policy_intencion
    decidir (final o límite) → persistir → END

Skills: en `preparar` se elige la skill del pedido (`busqueda-laboral` o
`adaptacion-cv`, con fallback explícito) y su cuerpo entra al contexto del agente. La skill
guía al agente; el agente usa las tools.

Decisiones de diseño:
- El `interrupt()` vive solo en los nodos de revisión: al reanudar, LangGraph re-ejecuta
  ese nodo desde el principio, así que antes del interrupt no hay efectos.
- Aprobar no es ejecutar: después de cada aprobación la policy vuelve a autorizar.
- Editar crea una versión nueva y vuelve a revisión; la edición del usuario no vuelve al
  generador (no se pisa lo que escribió).
- Cada efecto pasa por el registro de acciones (idempotencia): un doble click no repite.
- Límites explícitos de pasos, tool calls, tiempo y costo.
- Mínimo privilegio por skill: el modelo solo ve las tools que la skill declara en
  `tool-hints` y que además permite el estado del pedido. Una llamada a otra tool no se ejecuta.
- Progreso en vivo (`progreso.emitir`): cada nodo avisa qué está haciendo; quien corre el
  grafo en modo stream lo ve al instante.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import re
import time
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.errors import GraphInterrupt
from langgraph.types import interrupt
from pydantic import ValidationError

from ..cv.adaptacion import diff_de_edicion, validar_edicion
from .hitl import DecisionMismatchError, ProposedAction, apply_human_decision, build_action, canonical_hash
from ..llm.errors import CuotaAgotadaError, LLMError, mensaje_para_el_usuario
from ..memory import CandidateMemory
from ..observability import JsonlTraceStore, sanitize_for_trace
from ..schemas import huella_candidato
from ..security import delimitar
from ..skills_loader import SkillLoader
from ..sources.detalle import DetalleFetcher
from ..tools import ExecutionContext, ToolCall, ToolPolicy, ToolRegistry
from ..tools.analizar_vacante import FUENTES_SIN_DETALLE
from ..tools.evaluar_fit import cuantas_se_reutilizan
from ..memory.vacancy_repo import VacancyRepo
from ..observability import costo_usd
from .contexto import armar_contexto_agente, resumen_para_traza, vacantes_nombradas
from .deciders import Decider, VistaDecider
from .progreso import emitir, emitir_evento, mensaje_de_tool, motivo_skill

# Tools que solo tienen sentido si hay vacantes evaluadas, en este pedido o en uno anterior
# (allowed_tools por paso).
_TOOLS_POST_EVALUACION = {"analizar_vacante_profundo", "proponer_adaptar_cv"}

# Campos de la metadata de una tool que se conservan en el state (el resto, solo en la traza).
_METADATA_EN_STATE = (
    "status", "error_code", "authorized", "vacante_ids", "pendientes_ids", "vacante_id", "encontrados", "motivo", "fit",
    "rechazada", "decision_usuario", "cv_final", "cv_version",
)

# Llamadas repetidas permitidas antes de cortar por falta de progreso.
MAX_REPETICIONES = 2

# Skill que se carga si el selector no encuentra una clara (fallback explícito).
SKILL_POR_DEFECTO = "busqueda-laboral"
# El botón "Adaptar CV" no pasa por el selector: el pedido ya dice qué skill corresponde.
SKILL_PEDIDO_EXPLICITO = "adaptacion-cv"


# Ficha de cada nodo, junto al código que describe.
# La muestra el panel "Qué está haciendo Scout" al elegir un nodo. Un test exige que cada nodo
# del grafo tenga la suya, así no se desactualiza. `decide`: quién toma la decisión en ese nodo.
NODOS_INFO: dict[str, dict[str, str]] = {
    "preparar": {
        "fila": 0, "lado": "centro",
        "subtitulo": "carga perfil y elige la skill",
        "que_hace": "Lee el perfil y las preferencias confirmadas, elige la skill del pedido y arma lo fijo del "
                    "contexto. Sin perfil o con preferencias vencidas, termina pidiéndolas.",
        "decide": "código", "archivo": "src/scout/agent/graph.py · preparar()",
    },
    "decidir": {
        "fila": 1, "lado": "centro",
        "subtitulo": "elige la próxima tool",
        "que_hace": "El modelo lee el contexto armado con presupuesto y elige la próxima tool o termina. Antes, el "
                    "código revisa los límites (pasos, tools, tiempo, costo) y qué tools puede ver.",
        "decide": "modelo", "archivo": "src/scout/agent/graph.py · decidir()",
    },
    "ejecutar_tool": {
        "fila": 2, "lado": "centro",
        "subtitulo": "registry + policy",
        "que_hace": "Ejecuta la tool elegida por el registry: valida los argumentos, autoriza con la policy y "
                    "guarda la observación. Una tool que no se ofreció o repetida no se ejecuta.",
        "decide": "código", "archivo": "src/scout/agent/graph.py · ejecutar_tool()",
    },
    "pedido_explicito": {
        "fila": 0, "lado": "costado",
        "subtitulo": "botón Adaptar CV",
        "que_hace": "El usuario pidió adaptar el CV con el botón: el pedido cuenta como su aprobación y se registra "
                    "como decisión humana.",
        "decide": "vos", "archivo": "src/scout/agent/graph.py · pedido_explicito()",
    },
    "aprobar_intencion": {
        "fila": 3, "lado": "centro",
        "subtitulo": "⏸ ¿te adapto el CV?",
        "que_hace": "Pausa (interrupt) hasta que el usuario apruebe o rechace adaptar el CV para esa vacante. "
                    "La decisión queda atada a la versión y el hash de la propuesta.",
        "decide": "vos", "archivo": "src/scout/agent/graph.py · aprobar_intencion()",
    },
    "rechazar_propuesta": {
        "fila": 3, "lado": "costado",
        "subtitulo": "registra el rechazo",
        "que_hace": "Marca la vacante como rechazada (no se vuelve a proponer) y le avisa al agente, que sigue.",
        "decide": "código", "archivo": "src/scout/agent/graph.py · rechazar_propuesta()",
    },
    "policy_intencion": {
        "fila": 4, "lado": "centro",
        "subtitulo": "policy + vacante abierta",
        "que_hace": "Aprobar no es ejecutar: la policy vuelve a autorizar la acción concreta y se revisa que la "
                    "vacante siga publicada antes de gastar en el CV.",
        "decide": "código", "archivo": "src/scout/agent/graph.py · policy_intencion()",
    },
    "generar_cv": {
        "fila": 5, "lado": "centro",
        "subtitulo": "generador + revisor",
        "que_hace": "Genera el CV adaptado (generador → validador en código → revisor con checklist) con el registro "
                    "de acciones: si se cae a mitad, no se repite ni se duplica.",
        "decide": "modelo", "archivo": "src/scout/agent/graph.py · generar_cv() → tools/adaptar_cv.py",
    },
    "revisar_cv": {
        "fila": 6, "lado": "centro",
        "subtitulo": "⏸ revisá el CV",
        "que_hace": "Pausa (interrupt) para que el usuario acepte, edite o descarte el CV. Editar crea una versión "
                    "nueva que vuelve a revisión.",
        "decide": "vos", "archivo": "src/scout/agent/graph.py · revisar_cv()",
    },
    "validar_edicion": {
        "fila": 6, "lado": "costado",
        "subtitulo": "avisos + diff",
        "que_hace": "Revisa la edición del usuario solo para avisar (por ejemplo, algo que no está en el perfil) y "
                    "calcula el diff. No la bloquea: es su CV.",
        "decide": "código", "archivo": "src/scout/agent/graph.py · validar_edicion_nodo()",
    },
    "descartar_cv": {
        "fila": 7, "lado": "costado",
        "subtitulo": "descarta el borrador",
        "que_hace": "El usuario descartó el CV: el borrador queda marcado como descartado y el agente sigue.",
        "decide": "código", "archivo": "src/scout/agent/graph.py · descartar_cv()",
    },
    "guardar_cv": {
        "fila": 7, "lado": "centro",
        "subtitulo": "registry + policy",
        "que_hace": "Guarda el CV aceptado como final, por el registry y la policy, con idempotencia: un doble click "
                    "no lo guarda dos veces.",
        "decide": "código", "archivo": "src/scout/agent/graph.py · guardar_cv() → tools/guardar_cv.py",
    },
    "persistir": {
        "fila": 8, "lado": "centro",
        "subtitulo": "cierra el pedido",
        "que_hace": "Arma la respuesta final, registra tokens, costo y motivo de cierre del pedido.",
        "decide": "código", "archivo": "src/scout/agent/graph.py · persistir()",
    },
}


class ScoutState(TypedDict, total=False):
    """Estado chico y versionable del run: ids y resúmenes, no "todo el chat"."""

    run_id: str
    thread_id: str
    # Conversación (sesión) del pedido: va como session_id en cada evento de la traza.
    conversacion_id: str | None
    objetivo: str
    # Conversación previa ya compactada por el runner: resumen de lo viejo + ventana reciente.
    conversacion: dict
    pedido_explicito: str | None
    # Lo fijo del pedido para armar el contexto en cada paso (se calcula en `preparar`).
    secciones: dict
    datos: dict
    hay_evaluadas: bool
    # Tools que el modelo vio en la última decisión (estado ∩ skill): lo demás no se ejecuta.
    tools_visibles: list[str] | None
    observaciones: list[dict]
    step: int
    tool_calls: int
    firmas: list[str]
    repeticiones: int
    decision: dict | None
    pending_action: dict | None
    cv_action: dict | None
    cv_advertencias: list[str]
    cv_problemas: list[str]
    cv_sugerencias: list[str]
    cv_diff: dict | None
    hitl_error: str | None
    resultado_hitl: str | None
    answer: str | None
    stop_reason: str | None
    input_tokens: int
    output_tokens: int
    segmento_inicio: float


@dataclass
class AgentDeps:
    """Dependencias del grafo, construidas por la aplicación (no por el modelo)."""

    user_id: str
    registry: ToolRegistry
    policy: ToolPolicy
    repo: VacancyRepo
    memory: CandidateMemory
    decider: Decider
    traces: JsonlTraceStore
    skills: SkillLoader
    # Precios para estimar el costo de cada pedido (tokenomics).
    input_usd_per_million: float = 0.0
    output_usd_per_million: float = 0.0
    # Tope de costo por pedido; `None` = sin tope.
    max_costo_usd: float | None = None
    # Lector del detalle de la vacante, para revalidar que sigue abierta antes de generar.
    fetcher: DetalleFetcher | None = None
    max_steps: int = 12
    max_tool_calls: int = 20
    # Tope de análisis profundos por pedido: cada uno lee una página y llama al modelo.
    max_analisis_profundos: int = 3
    timeout_s: float = 120.0


def _resumen_de_resultado(tool: str, ok: bool, metadata: dict) -> str:
    """Una línea para el progreso en vivo (sin datos personales)."""
    if not ok:
        return f"No se pudo ({metadata.get('error_code') or 'error'})"
    if tool == "buscar_vacantes":
        return (f"{len(metadata.get('vacante_ids') or [])} para evaluar, "
                f"{len(metadata.get('descartadas') or [])} descartadas por tus condiciones")
    if tool == "evaluar_fit":
        resultados = metadata.get("resultados") or []
        recomendadas = sum(1 for r in resultados if r.get("recomendacion") == "avanzar")
        return f"{len(resultados)} evaluadas, {recomendadas} recomendadas"
    return "Listo"


# Cierre de un pedido que corta por un límite: por qué cortó, en una línea.
_MOTIVO_DEL_CORTE = {
    "max_steps": "Llegué al máximo de pasos de este pedido.",
    "budget": "Llegué al máximo de herramientas por pedido.",
    "timeout": "Se acabó el tiempo de este pedido.",
    "sin_progreso": "Corté porque estaba repitiendo el mismo paso sin avanzar.",
    "presupuesto_costo": "Llegué al costo máximo de este pedido.",
}
_ORDEN_RECOMENDACION = {"avanzar": 0, "revisar": 1}


def fuentes_sin_respuesta(observaciones: list[dict]) -> bool:
    """Hubo búsquedas en el pedido y ninguna pudo consultar las fuentes."""
    busquedas = [o for o in observaciones if o.get("tool") == "buscar_vacantes"]
    return bool(busquedas) and not any(o.get("ok") for o in busquedas)


# Tope de vacantes por llamada a `evaluar_fit` (el mismo que valida la tool).
MAX_LOTE_EVALUACION = 10


def completar_lote(ids: list, observaciones: list[dict], pendientes_previas: list[str] | None = None,
                   *, nombradas: set[str] | frozenset = frozenset()) -> list[str]:
    """Los ids que se evalúan de verdad cuando el modelo pide `evaluar_fit`.

    Copiar diez ids largos al pie de la letra es una tarea mecánica en la que el modelo se equivoca
    (pasa los primeros cuatro y corta, o deja una coma pegada). Decidir *cuándo* evaluar es del
    modelo; armar la lista completa lo hace el código:

    - Si en este pedido hubo una búsqueda y los ids del modelo son parte de las que eligió
      (`vacante_ids`), se evalúan todas las elegidas; si son parte de las que quedaron afuera
      (`pendientes_ids`, el segundo lote), todas esas.
    - Sin búsqueda en el pedido ("evaluá las que faltan"), lo mismo con las pendientes de la
      búsqueda anterior, salvo que el usuario haya nombrado una vacante puntual (`nombradas`).
    - Cualquier otro caso (una vacante pegada o ya evaluada) queda como lo pidió el modelo.

    No se agregan las que ya se evaluaron en este pedido y nunca pasa de diez. Los ids se limpian
    de espacios y puntuación sueltos.
    """
    limpios: list[str] = []
    for vid in ids:
        vid = str(vid).strip(" \t\n,;.\"'")
        if vid and vid not in limpios:
            limpios.append(vid)
    seleccion: list[str] | None = None
    pendientes: list[str] = []
    evaluadas: set[str] = set()
    for obs in observaciones:
        metadata = obs.get("metadata") or {}
        if obs.get("tool") == "buscar_vacantes" and obs.get("ok"):
            seleccion = list(metadata.get("vacante_ids") or [])
            pendientes = list(metadata.get("pendientes_ids") or [])
        elif obs.get("tool") == "evaluar_fit" and obs.get("ok"):
            evaluadas.update(r["vacante_id"] for r in metadata.get("resultados") or [])
    if seleccion is None:
        if set(limpios) & set(nombradas):
            return limpios
        listas = [list(pendientes_previas or [])]
    else:
        listas = [seleccion, pendientes]
    pedidos = set(limpios)
    for lista in listas:
        if pedidos and pedidos <= set(lista):
            return [vid for vid in lista if vid in pedidos or vid not in evaluadas][:MAX_LOTE_EVALUACION]
    return limpios


# El usuario pidió explícitamente no recibir una propuesta ("solo evaluá", "no me propongas nada").
_SIN_PROPUESTA = re.compile(
    r"\b(no\s+(me\s+)?(propongas|propong[aá]s|adaptes|adapt[eé]s)|sin\s+(proponer|propuesta|adaptar)"
    r"|solo\s+(evalu|busc|mostr|list)|solamente\s+(evalu|busc|mostr|list))", re.IGNORECASE)


def vacante_para_proponer(observaciones: list[dict], abiertas: list[dict], objetivo: str) -> dict | None:
    """La vacante que el código propone cuando el modelo respondió en texto en vez de proponer.

    La skill pide proponer la mejor "avanzar" con `proponer_adaptar_cv` (así aparecen los botones
    de aprobación) en lugar de preguntar en texto; esta regla lo garantiza. Devuelve
    `{"vacante_id", "fit"}` o `None` si no corresponde:

    - no se evaluó nada "avanzar" en este pedido, o ya se intentó una propuesta en este pedido;
    - el usuario pidió no recibir propuestas;
    - hay propuestas esperando tu decisión (`abiertas`) y la mejor nueva no las supera en encaje
      (se propone de a una, salvo que aparezca una mejor).

    Nunca se propone una vacante que ya tiene una propuesta abierta. La propuesta igual pasa por
    las reglas de `proponer_adaptar_cv` y espera la aprobación del usuario.
    """
    if _SIN_PROPUESTA.search(objetivo or ""):
        return None
    if any(o.get("tool") == "proponer_adaptar_cv" for o in observaciones):
        return None
    ultimas: dict[str, dict] = {}
    for obs in observaciones:
        if obs.get("tool") == "evaluar_fit" and obs.get("ok"):
            for r in (obs.get("metadata") or {}).get("resultados") or []:
                ultimas[r["vacante_id"]] = r
    ya_abiertas = {a["vacante_id"] for a in abiertas}
    candidatas = [r for r in ultimas.values()
                  if r.get("recomendacion") == "avanzar" and r.get("status") not in ("ERROR", "NO_EVALUABLE")
                  and r["vacante_id"] not in ya_abiertas]
    if not candidatas:
        return None
    mejor = max(candidatas, key=lambda r: r.get("fit") or 0)  # a igual encaje, la primera evaluada
    if abiertas and (mejor.get("fit") or 0) <= max((a.get("fit") or 0) for a in abiertas):
        return None
    return {"vacante_id": mejor["vacante_id"], "fit": mejor.get("fit")}


def resumen_de_evaluadas(observaciones: list[dict], obtener_vacante, *, n: int = 3) -> str | None:
    """Las mejores vacantes evaluadas en el pedido, para no cerrar con las manos vacías.

    Sale de las observaciones del State (sin llamar al modelo): la última evaluación de cada
    vacante, sin las descartadas ni las que fallaron, ordenadas por recomendación y encaje. Así,
    un pedido que corta por un límite igual muestra lo que encontró.
    """
    ultimas: dict[str, dict] = {}
    for obs in observaciones:
        if obs.get("tool") == "evaluar_fit":
            for r in (obs.get("metadata") or {}).get("resultados") or []:
                ultimas[r["vacante_id"]] = r
    utiles = [r for r in ultimas.values()
              if r.get("recomendacion") in _ORDEN_RECOMENDACION and r.get("status") not in ("ERROR", "NO_EVALUABLE")]
    if not utiles:
        return None
    utiles.sort(key=lambda r: (_ORDEN_RECOMENDACION[r["recomendacion"]], -(r.get("fit") or 0)))
    lineas = []
    for r in utiles[:n]:
        vacante = obtener_vacante(r["vacante_id"])
        nombre = f"{vacante.titulo} · {vacante.empresa}" if vacante else r["vacante_id"]
        linea = f"- **{nombre}**: encaje {r.get('fit') or 0}%, {r['recomendacion']}"
        if r.get("falta_info"):
            linea += f" (no informa: {', '.join(r['falta_info'])})"
        lineas.append(linea)
    texto = "Lo mejor que evalué:\n" + "\n".join(lineas)
    if utiles[0]["recomendacion"] == "avanzar":
        texto += "\n\nSi querés, pedime que adapte el CV para alguna de estas."
    return texto


def build_graph(deps: AgentDeps, checkpointer):
    """Construye y compila el grafo con el checkpointer elegido (SqliteSaver en producción)."""

    def trace(state: ScoutState, event: str, **payload: Any) -> None:
        # Cada evento lleva run_id (la ejecución lógica) y thread_id (lo que usa el checkpointer).
        deps.traces.append(run_id=state.get("run_id", "?"), session_id=state.get("conversacion_id") or deps.user_id,
                           event=event,
                           payload={**payload, "thread_id": state.get("thread_id")})

    def contexto_de_ejecucion(state: ScoutState, *, allow_drafts: bool = False) -> ExecutionContext:
        # Contexto confiable: lo arma la app. `pidio_adaptar` sale de la skill elegida para el
        # pedido del usuario, no de lo que diga el modelo.
        return ExecutionContext(user_id=deps.user_id, run_id=state["run_id"], allow_drafts=allow_drafts,
                                pidio_adaptar=(state.get("datos") or {}).get("skill") == SKILL_PEDIDO_EXPLICITO)

    def trazar_eventos_skill(state: ScoutState) -> None:
        """Pasa a la traza del run lo que el SkillLoader leyó (qué skill, qué recurso, qué versión)."""
        for evento in deps.skills.drain_events():
            nombre = evento.pop("event")
            if nombre != "metadata_read":  # leer frontmatter es ruido; importa qué se cargó
                trace(state, f"skill_{nombre}" if not nombre.startswith("skill") else nombre, **evento)

    def elegir_skill(state: ScoutState) -> dict:
        """Elige la skill del pedido: explicable, con fallback explícito."""
        if state.get("pedido_explicito"):
            return {"selected": SKILL_PEDIDO_EXPLICITO, "reason": "pedido_explicito", "candidates": []}
        seleccion = deps.skills.choose(state["objetivo"])
        return {
            "selected": seleccion.selected or SKILL_POR_DEFECTO,
            "reason": seleccion.reason,
            "candidates": [
                {"name": c["name"], "score": c["score"], "matched": c["matched_positive"]}
                for c in seleccion.candidates
            ],
        }

    def linea_de_vacante(v, r) -> str:
        return (f"- {v.id}: {v.titulo} · {v.empresa} — {r.status}, fit "
                f"{r.evaluacion.fit if r.evaluacion else '-'}, {r.recomendacion}")

    def vacantes_recientes() -> tuple[str, list]:
        """Lista compacta de vacantes ya evaluadas, como dato no confiable (títulos externos)."""
        huella = huella_candidato(deps.memory.cargar_perfil(), deps.memory.cargar_preferencias())
        recientes = deps.repo.evaluaciones_recientes(deps.user_id, n=10, candidato_hash=huella)
        lineas = [linea_de_vacante(v, r) for v, r in recientes]
        return (delimitar("vacantes_evaluadas", "\n".join(lineas)) if lineas else ""), recientes

    def vacante_nombrada(objetivo: str, recientes: list) -> str:
        """Si el pedido de adaptar el CV nombra vacantes ya evaluadas, cuáles son (lo resuelve el código)."""
        evaluaciones = {v.id: r for v, r in recientes}
        nombradas = vacantes_nombradas(objetivo, [v for v, _ in recientes])
        if not nombradas:
            return ""
        lineas = "\n".join(linea_de_vacante(v, evaluaciones[v.id]) for v in nombradas)
        aviso = ("El usuario se refiere a esta vacante, que ya está evaluada: usá su id."
                 if len(nombradas) == 1 else
                 "Coinciden varias vacantes ya evaluadas con lo que nombró el usuario: preguntale cuál.")
        return aviso + "\n" + delimitar("vacante_nombrada", lineas)

    def lote_completo(state: ScoutState, decision: dict) -> dict:
        """La decisión de evaluar con la lista de ids completa (ver `completar_lote`); queda en la traza."""
        pedidos = list(decision["arguments"].get("vacante_ids") or [])
        conversacion = state.get("conversacion") or {}
        previas = list(conversacion.get("pendientes_ids") or [])
        nombradas = set()
        if previas and not any(o.get("tool") == "buscar_vacantes" for o in state["observaciones"]):
            vacantes = [v for v in (deps.repo.obtener_vacante(vid) for vid in previas) if v is not None]
            nombradas = {v.id for v in vacantes_nombradas(state["objetivo"], vacantes)}
        ids = completar_lote(pedidos, state["observaciones"], previas, nombradas=nombradas)
        if ids == pedidos:
            return decision
        limpios = completar_lote(pedidos, [])  # sin listas de referencia: solo limpia los ids
        trace(state, "lote_completado", pedidos=len(pedidos), evaluadas=len(ids),
              agregadas=len([vid for vid in ids if vid not in limpios]))
        return {**decision, "arguments": {**decision["arguments"], "vacante_ids": ids}}

    def ejecutar_efecto(state: ScoutState, accion: ProposedAction, tool: str, args: dict, estado_cv: str) -> dict:
        """Ejecuta un efecto aprobado pasando por el registro de acciones (idempotencia).

        1. Si la acción ya está **confirmada**, no se repite (doble click, rerun).
        2. Si quedó **intentada** (la app se cayó a mitad), primero se busca el resultado que
           dejó (el CV guardado con esa clave) y se confirma: no se gasta ni se duplica.
        3. Si no, se marca el intento, se ejecuta por el registry (policy incluida) y, si salió
           bien, se confirma. Cada paso queda en la traza (`execution_started`/`_result`).

        Returns:
            El `ToolResult` como dict (`ok`, `content`, `metadata`).
        """
        clave = accion.idempotency_key
        hecho = deps.repo.accion_ejecutada(clave)
        if hecho is not None:
            trace(state, "execution_result", tool=tool, idempotency_key=clave, result="already_confirmed", ok=hecho["ok"])
            return hecho
        previo = deps.repo.estado_accion(clave)
        if previo and previo[0] == "attempted":
            cv = deps.repo.cv_por_accion(deps.user_id, clave, estado=estado_cv)
            if cv is not None:
                recuperado = {"ok": True, "content": f"CV recuperado para {cv.vacante_id} (versión {cv.version}).",
                              "metadata": {"status": "success", "vacante_id": cv.vacante_id,
                                           "cv_version": cv.version, "recuperado": True}}
                deps.repo.registrar_accion(deps.user_id, clave, recuperado)
                trace(state, "execution_result", tool=tool, idempotency_key=clave, result="recovered", ok=True)
                return recuperado

        intento = deps.repo.marcar_intento(deps.user_id, clave)
        trace(state, "execution_started", tool=tool, idempotency_key=clave, attempt=intento)
        # Sin el contenido del CV: en el evento en vivo va solo la vacante y la versión.
        emitir_evento("tool", tool=tool, fase="inicio",
                      argumentos={k: v for k, v in args.items() if k in ("vacante_id", "version_propuesta")})
        result = deps.registry.run(
            ToolCall(tool_name=tool, arguments={**args, "clave_accion": clave}),
            context=contexto_de_ejecucion(state, allow_drafts=True),
            policy=deps.policy,
        )
        trazar_eventos_skill(state)
        emitir_evento("tool", tool=tool, fase="fin", ok=result.ok,
                      resumen="listo" if result.ok else str(result.metadata.get("error_code") or "error"),
                      ms=result.metadata.get("latency_ms"), error_code=result.metadata.get("error_code"),
                      tokens_entrada=int(result.metadata.get("input_tokens", 0) or 0),
                      tokens_salida=int(result.metadata.get("output_tokens", 0) or 0))
        trace(state, "execution_result", tool=tool, idempotency_key=clave, attempt=intento,
              result="success" if result.ok else "error", ok=result.ok, status=result.metadata.get("status"),
              error_code=result.metadata.get("error_code"),
              error=None if result.ok else str(result.metadata.get("error") or result.content)[:300])
        if result.ok:
            deps.repo.registrar_accion(deps.user_id, clave, result.model_dump())
        return result.model_dump()

    def revalidar_vacante(state: ScoutState, vacante_id: str) -> str | None:
        """Antes de gastar en generar el CV, confirma que la vacante sigue abierta.

        La memoria no es ground truth: lo que se guardó al buscar pudo cambiar. Un 404/410
        es evidencia de cierre: se marca cerrada y no se genera. Una falla de red **no** es
        evidencia de cierre: se registra y se sigue.

        Returns:
            El motivo para no generar, o `None` si se puede seguir.
        """
        vacante = deps.repo.obtener_vacante(vacante_id)
        if deps.fetcher is None or vacante is None:
            return None
        if vacante.fuente in FUENTES_SIN_DETALLE:
            trace(state, "revalidation_skipped", vacante_id=vacante_id, reason=f"{vacante.fuente} no permite leer la página")
            return None
        detalle = deps.fetcher.leer(vacante.id, vacante.url)
        if detalle.error_code == "vacante_cerrada":
            deps.repo.guardar_vacante(vacante.model_copy(update={"cerrada": True}))
            trace(state, "vacancy_closed", vacante_id=vacante_id)
            return f"La vacante {vacante.titulo} · {vacante.empresa} ya no está publicada: no generé el CV."
        trace(state, "revalidation", vacante_id=vacante_id, ok=detalle.ok, error_code=detalle.error_code)
        return None

    def costo_del_pedido(state: ScoutState) -> float:
        return costo_usd(state.get("input_tokens", 0), state.get("output_tokens", 0),
                         input_usd_per_million=deps.input_usd_per_million,
                         output_usd_per_million=deps.output_usd_per_million)

    def analisis_agotados(state: ScoutState) -> bool:
        """¿Se usaron todos los análisis profundos del pedido? Cuenta los que se ejecutaron."""
        hechos = sum(
            1 for o in state.get("observaciones", [])
            if o["tool"] == "analizar_vacante_profundo" and (o.get("metadata") or {}).get("authorized")
        )
        return hechos >= deps.max_analisis_profundos

    def hay_algo_para_profundizar(state: ScoutState) -> bool:
        """¿Alguna vacante evaluada en este pedido quedó con datos faltantes y se puede leer su página?

        Las de fuentes sin detalle (Himalayas: su página bloquea la lectura) no se pueden profundizar:
        si son las únicas, la tool no se ofrece y el agente no pierde un paso intentándolo. Si en el
        pedido no se evaluó nada (por ejemplo, "profundizá la de Acme"), se ofrece como siempre.
        """
        resultados = [r for o in state["observaciones"] if o["tool"] == "evaluar_fit" and o["ok"]
                      for r in (o.get("metadata") or {}).get("resultados", [])]
        if not resultados:
            return True
        return any(r.get("falta_info") and r["vacante_id"].split(":", 1)[0] not in FUENTES_SIN_DETALLE
                   for r in resultados)

    def observacion(tool: str, ok: bool, content: str, metadata: dict | None = None) -> dict:
        """Observación compacta para el state (State chico; el detalle va a la traza).

        El checkpointer copia el state en cada paso: se guardan solo los ids y campos que leen
        los deciders y el grafo. La metadata completa de la tool queda en el evento
        `observation` de la traza y los datos de dominio en el repo.
        """
        metadata = metadata or {}
        compacta = {clave: metadata[clave] for clave in _METADATA_EN_STATE if clave in metadata}
        if "resultados" in metadata:
            compacta["resultados"] = [
                {clave: r.get(clave) for clave in ("vacante_id", "status", "fit", "recomendacion", "falta_info")}
                for r in metadata["resultados"]
            ]
        return {"tool": tool, "ok": ok, "content": content, "metadata": compacta}

    # -- 1. Preparación ---------------------------------------------

    def preparar(state: ScoutState) -> dict:
        perfil = deps.memory.cargar_perfil()
        base = {"observaciones": [], "step": 0, "tool_calls": 0, "firmas": [], "repeticiones": 0,
                "input_tokens": 0, "output_tokens": 0,
                "segmento_inicio": time.time(), "cv_advertencias": [], "cv_problemas": [], "cv_sugerencias": []}
        trace(state, "run_started", objetivo=state["objetivo"])
        if perfil is None:
            return {**base, "stop_reason": "sin_perfil",
                    "answer": "Antes de buscar necesito conocerte: adjuntá tu CV (PDF o DOCX) con el 📎 "
                              "y confirmá tu perfil."}
        vencidos = deps.memory.campos_vencidos()
        if vencidos:
            return {**base, "stop_reason": "preferencias_vencidas",
                    "answer": f"Tus preferencias de {', '.join(vencidos)} vencieron: confirmalas antes de buscar."}

        prefs = deps.memory.cargar_preferencias()
        eleccion = elegir_skill(state)
        skill = deps.skills.load(eleccion["selected"])
        emitir("preparar", "Leí tu perfil y tus preferencias", skill=skill["name"])
        emitir_evento("skill", skill=skill["name"], version=skill["version"], motivo=motivo_skill(eleccion["reason"]),
                      decidido_por="código")
        trace(state, "skill_selected", skill=skill["name"], version=skill["version"],
              reason=eleccion["reason"], candidates=eleccion["candidates"])
        trazar_eventos_skill(state)
        recientes, evaluadas_recientes = vacantes_recientes()
        hay_evaluadas = bool(evaluadas_recientes)
        # Para adaptar el CV, la vacante que nombra el usuario la encuentra el código, no el modelo.
        nombrada = vacante_nombrada(state["objetivo"], evaluadas_recientes) if skill["name"] == "adaptacion-cv" else ""

        conversacion = state.get("conversacion") or {}
        secciones = {
            "skill_titulo": f"Skill: {skill['name']} (v{skill['version']})",
            "skill": skill["instructions"],
            "perfil": json.dumps({
                "seniority": perfil.seniority,
                "skills": [s.nombre for s in perfil.skills],
                "experiencias": [f"{e.rol} en {e.empresa}" for e in perfil.experiencias],
            }, ensure_ascii=False),
            "preferencias": prefs.model_dump_json() if prefs else "",
            "vacante_nombrada": nombrada,
            "vacantes_evaluadas": recientes,
            "vacantes_pendientes": conversacion.get("pendientes", ""),
            "conversacion_resumen": conversacion.get("resumen", ""),
            "conversacion_reciente": conversacion.get("reciente", ""),
        }
        roles = (prefs.roles_buscados if prefs else []) or [e.rol for e in perfil.experiencias]
        datos = {"consulta": roles[0] if roles else None, "skill": skill["name"], "tools_skill": skill["tool_hints"]}
        return {**base, "secciones": secciones, "datos": datos, "hay_evaluadas": hay_evaluadas}

    def ruta_preparar(state: ScoutState) -> str:
        if state.get("stop_reason"):
            return "persistir"
        return "pedido_explicito" if state.get("pedido_explicito") else "decidir"

    # -- 2. Ejecución: Agent Loop ------------------------------------

    def decidir(state: ScoutState) -> dict:
        if state["step"] >= deps.max_steps:
            return {"stop_reason": "max_steps", "decision": None}
        if state["tool_calls"] >= deps.max_tool_calls:
            return {"stop_reason": "budget", "decision": None}
        if state.get("repeticiones", 0) >= MAX_REPETICIONES:
            return {"stop_reason": "sin_progreso", "decision": None}
        if time.time() - state["segmento_inicio"] > deps.timeout_s:
            return {"stop_reason": "timeout", "decision": None}
        if deps.max_costo_usd is not None and costo_del_pedido(state) >= deps.max_costo_usd:
            return {"stop_reason": "presupuesto_costo", "decision": None}

        context = contexto_de_ejecucion(state)
        declarations = deps.registry.function_declarations(context=context, policy=deps.policy)
        evaluo = state.get("hay_evaluadas") or any(
            o["tool"] == "evaluar_fit" and o["ok"] for o in state["observaciones"]
        )
        if not evaluo:
            declarations = [d for d in declarations if d["name"] not in _TOOLS_POST_EVALUACION]
        if analisis_agotados(state) or not hay_algo_para_profundizar(state):
            declarations = [d for d in declarations if d["name"] != "analizar_vacante_profundo"]
        tools_skill = (state.get("datos") or {}).get("tools_skill")
        if tools_skill:
            declarations = [d for d in declarations if d["name"] in tools_skill]
        emitir("decidir", "Pensando el próximo paso", paso=state["step"] + 1)

        contexto = armar_contexto_agente(
            secciones=state["secciones"], objetivo=state["objetivo"], observaciones=state["observaciones"],
        )
        vista = VistaDecider(
            objetivo=state["objetivo"],
            contexto=contexto["text"],
            observaciones=state["observaciones"],
            declarations=declarations,
            datos=state.get("datos", {}),
        )
        modelo = getattr(deps.decider, "model", None)
        inicio = time.perf_counter()
        try:
            resultado = deps.decider.decide(vista)
        except LLMError as exc:
            trace(state, "decision_error", error=str(exc)[:300], error_type=type(exc).__name__)
            return {"stop_reason": "cuota_agotada" if isinstance(exc, CuotaAgotadaError) else "unrecoverable_error",
                    "decision": None, "answer": mensaje_para_el_usuario(exc)}

        ms = round((time.perf_counter() - inicio) * 1000)
        decision = resultado.decision
        # Quién decidió este paso: el modelo (Gemini) o, en la demo y los tests, un guion.
        decidido_por = "modelo" if modelo else "guion"
        trace(state, "decision", step=state["step"] + 1, decision=sanitize_for_trace(decision.model_dump()),
              tools_visibles=[d["name"] for d in declarations], contexto=resumen_para_traza(contexto),
              input_tokens=resultado.input_tokens, output_tokens=resultado.output_tokens,
              llamadas_ignoradas=resultado.llamadas_ignoradas, modelo=modelo or "guion", ms=ms,
              decidido_por=decidido_por)
        emitir_evento("modelo", paso=state["step"] + 1, modelo=modelo or "guion", ms=ms,
                      tokens_entrada=resultado.input_tokens, tokens_salida=resultado.output_tokens,
                      tool=decision.tool_name if decision.action == "tool" else None, decidido_por=decidido_por)
        decision_final = decision.model_dump()
        visibles = [d["name"] for d in declarations]
        if decision.action == "final" and "proponer_adaptar_cv" in visibles \
                and (state.get("datos") or {}).get("skill") == "busqueda-laboral":
            # El modelo respondió en texto: si hay una "avanzar" para proponer, la propone el código.
            elegida = vacante_para_proponer(state["observaciones"],
                                            (state.get("conversacion") or {}).get("propuestas_abiertas") or [],
                                            state["objetivo"])
            if elegida:
                fit = elegida.get("fit")
                decision_final = {
                    "action": "tool", "tool_name": "proponer_adaptar_cv", "final_answer": None, "razon": None,
                    "arguments": {"vacante_id": elegida["vacante_id"],
                                  "motivo": f"Es la que mejor encaja ({fit}%) entre las recomendadas para avanzar."},
                }
                trace(state, "propuesta_automatica", vacante_id=elegida["vacante_id"], fit=fit,
                      abiertas=len((state.get("conversacion") or {}).get("propuestas_abiertas") or []))
        return {
            "decision": decision_final,
            "tools_visibles": visibles,
            # Los campos de ruteo de una pausa anterior no se arrastran a la próxima ruta.
            "resultado_hitl": None,
            "hitl_error": None,
            "step": state["step"] + 1,
            "input_tokens": state["input_tokens"] + resultado.input_tokens,
            "output_tokens": state["output_tokens"] + resultado.output_tokens,
        }

    def ruta_decidir(state: ScoutState) -> str:
        decision = state.get("decision")
        if decision is None or decision["action"] == "final":
            return "persistir"
        return "ejecutar_tool"

    def ejecutar_tool(state: ScoutState) -> dict:
        decision = state["decision"]
        if decision["tool_name"] == "evaluar_fit":
            decision = lote_completo(state, decision)
        if decision["tool_name"] == "analizar_vacante_profundo" and analisis_agotados(state):
            obs = observacion(decision["tool_name"], False,
                              f"Ya se hicieron los {deps.max_analisis_profundos} análisis profundos de este pedido: "
                              "decidí con lo que tenés.", {"status": "failed", "error_code": "budget_exhausted"})
            trace(state, "budget_exhausted", tool=decision["tool_name"], limite=deps.max_analisis_profundos)
            return {"observaciones": state["observaciones"] + [obs], "pending_action": None}
        firma = f"{decision['tool_name']}:{canonical_hash(decision['arguments'])}"
        firmas = state.get("firmas", [])
        if firma in firmas:
            # Misma tool con los mismos argumentos: el resultado no va a cambiar. No se
            # ejecuta otra vez; se le avisa al agente y se cuenta para cortar si insiste.
            trace(state, "repeated_call", tool=decision["tool_name"], repeticion=state.get("repeticiones", 0) + 1)
            obs = observacion(decision["tool_name"], False,
                              "Ya llamaste a esta tool con los mismos argumentos en este pedido: el resultado "
                              "no va a cambiar. Usá el resultado anterior (por ejemplo, evaluá los ids que "
                              "devolvió la búsqueda) o respondé al usuario.",
                              {"status": "failed", "error_code": "repeated_call"})
            return {"observaciones": state["observaciones"] + [obs], "pending_action": None,
                    "repeticiones": state.get("repeticiones", 0) + 1}
        visibles = state.get("tools_visibles")
        if visibles is not None and decision["tool_name"] not in visibles:
            # El modelo pidió una tool que no se le ofreció (fuera de la skill o del paso): no se ejecuta.
            metadata = {"status": "failed", "error_code": "unavailable_tool", "authorized": False,
                        "authorization_reason": "tool no disponible para esta skill o en este paso"}
            obs = observacion(decision["tool_name"], False,
                              f"La tool {decision['tool_name']} no está disponible en este paso. "
                              f"Usá alguna de estas: {', '.join(visibles) or 'ninguna'}, o respondé al usuario.",
                              metadata)
            trace(state, "observation", tool=decision["tool_name"], ok=False,
                  arguments=sanitize_for_trace(decision["arguments"]), metadata=metadata)
            return {"observaciones": state["observaciones"] + [obs], "pending_action": None,
                    "firmas": firmas + [firma]}
        reutilizadas = 0
        if decision["tool_name"] == "evaluar_fit":
            # Las que ya tienen una evaluación vigente se reutilizan: el aviso cuenta solo las nuevas.
            ids = list(decision["arguments"].get("vacante_ids") or [])
            reutilizadas = cuantas_se_reutilizan(deps.repo, deps.user_id, ids, deps.memory.cargar_perfil(),
                                                 deps.memory.cargar_preferencias(), deps.skills)
        emitir("tool", mensaje_de_tool(decision["tool_name"], decision["arguments"], reutilizadas=reutilizadas),
               tool=decision["tool_name"])
        emitir_evento("tool", tool=decision["tool_name"], fase="inicio",
                      argumentos=sanitize_for_trace(decision["arguments"]))
        result = deps.registry.run(
            ToolCall(tool_name=decision["tool_name"], arguments=decision["arguments"]),
            context=contexto_de_ejecucion(state),
            policy=deps.policy,
        )
        trazar_eventos_skill(state)
        resumen = _resumen_de_resultado(decision["tool_name"], result.ok, result.metadata)
        emitir("tool_resultado", resumen, tool=decision["tool_name"], ok=result.ok)
        emitir_evento("tool", tool=decision["tool_name"], fase="fin", ok=result.ok, resumen=resumen,
                      ms=result.metadata.get("latency_ms"), error_code=result.metadata.get("error_code"),
                      tokens_entrada=int(result.metadata.get("input_tokens", 0) or 0),
                      tokens_salida=int(result.metadata.get("output_tokens", 0) or 0))
        obs = observacion(decision["tool_name"], result.ok, result.content, result.metadata)
        trace(state, "observation", tool=decision["tool_name"], ok=result.ok,
              arguments=sanitize_for_trace(decision["arguments"]), metadata=sanitize_for_trace(result.metadata))
        nuevas_firmas = firmas + [firma]
        if decision["tool_name"] == "analizar_vacante_profundo" and result.ok:
            # Profundizar cambia los datos: volver a evaluar las mismas vacantes es legítimo.
            nuevas_firmas = [f for f in nuevas_firmas if not f.startswith("evaluar_fit:")]
        update = {
            "observaciones": state["observaciones"] + [obs],
            "firmas": nuevas_firmas,
            "tool_calls": state["tool_calls"] + 1,
            "input_tokens": state["input_tokens"] + int(result.metadata.get("input_tokens", 0) or 0),
            "output_tokens": state["output_tokens"] + int(result.metadata.get("output_tokens", 0) or 0),
            "pending_action": None,
        }
        if decision["tool_name"] == "proponer_adaptar_cv" and result.ok:
            accion = build_action(
                tool_name="adaptar_cv",
                args={"vacante_id": result.metadata["vacante_id"]},
                rationale=result.metadata["motivo"],
                evidence_used=[f"fit {result.metadata.get('fit')}"],
                risk_level="medium",
            )
            update["pending_action"] = accion.model_dump()
            trace(state, "approval_requested", action_id=accion.action_id, proposal_version=accion.version,
                  args_hash=accion.args_hash, tool=accion.tool_name)
        return update

    def ruta_ejecutar(state: ScoutState) -> str:
        return "aprobar_intencion" if state.get("pending_action") else "decidir"

    # -- HITL 1: aprobar la intención --------------------------------

    def pedido_explicito(state: ScoutState) -> dict:
        """El usuario pidió adaptar el CV: el pedido explícito cuenta como la decisión humana."""
        accion = build_action(
            tool_name="adaptar_cv",
            args={"vacante_id": state["pedido_explicito"]},
            rationale="Pedido explícito del usuario",
            risk_level="medium",
        )
        trace(state, "human_decision", decision="approve", origin="explicit_request", pausa="pedido_explicito",
              action_id=accion.action_id, proposal_version=accion.version, args_hash=accion.args_hash)
        return {"pending_action": accion.model_dump(), "resultado_hitl": "approved"}

    def aprobar_intencion(state: ScoutState) -> dict:
        accion = ProposedAction(**state["pending_action"])
        vacante = deps.repo.obtener_vacante(accion.args["vacante_id"])
        evaluacion = deps.repo.ultima_evaluacion(deps.user_id, accion.args["vacante_id"])
        # Nada con efectos antes del interrupt: este bloque se re-ejecuta al reanudar.
        respuesta = interrupt({
            "tipo": "aprobar_intencion",
            "accion": accion.model_dump(),
            "vacante": {
                "id": vacante.id, "titulo": vacante.titulo, "empresa": vacante.empresa, "url": vacante.url,
            } if vacante else None,
            "evaluacion": evaluacion.model_dump(mode="json") if evaluacion else None,
            "error": state.get("hitl_error"),
        })
        try:
            outcome = apply_human_decision(accion, respuesta, editable_fields=set())
        except (DecisionMismatchError, ValidationError, ValueError) as exc:
            return {"hitl_error": str(exc)[:200], "resultado_hitl": "invalida"}
        trace(state, "human_decision", decision=outcome.decision.decision, actor=outcome.decision.actor, pausa="aprobar_intencion",
              action_id=accion.action_id, proposal_version=accion.version, comment=outcome.decision.comment)
        return {"resultado_hitl": outcome.status, "hitl_error": None, "segmento_inicio": time.time(),
                "datos": {**state.get("datos", {}), "comentario": outcome.decision.comment}}

    def ruta_aprobar(state: ScoutState) -> str:
        return {"approved": "policy_intencion", "rejected": "rechazar_propuesta"}.get(
            state["resultado_hitl"], "aprobar_intencion"
        )

    def rechazar_propuesta(state: ScoutState) -> dict:
        vacante_id = state["pending_action"]["args"]["vacante_id"]
        comentario = state.get("datos", {}).get("comentario") or None
        deps.repo.marcar_rechazada(deps.user_id, vacante_id, comentario)
        obs = observacion("proponer_adaptar_cv", False,
                          f"El usuario rechazó adaptar el CV para {vacante_id}" + (f": {comentario}" if comentario else "."),
                          {"vacante_id": vacante_id, "rechazada": True})
        return {"observaciones": state["observaciones"] + [obs], "pending_action": None}

    def policy_intencion(state: ScoutState) -> dict:
        """Aprobar no es ejecutar: la policy vuelve a autorizar la llamada concreta."""
        accion = ProposedAction(**state["pending_action"])
        tool = deps.registry.tools["adaptar_cv"]
        context = contexto_de_ejecucion(state, allow_drafts=True)
        denial = deps.policy.authorize(context, tool, accion.args)
        if denial:
            trace(state, "policy_denied", action_id=accion.action_id, reason=denial)
            obs = observacion("adaptar_cv", False, f"No se pudo adaptar el CV: {denial}", {"vacante_id": accion.args["vacante_id"]})
            return {"observaciones": state["observaciones"] + [obs], "pending_action": None, "resultado_hitl": "denegada"}
        trace(state, "policy_authorized", action_id=accion.action_id, args_hash=accion.args_hash)
        emitir("revalidar", "Confirmando que la vacante siga publicada")
        cerrada = revalidar_vacante(state, accion.args["vacante_id"])
        if cerrada:
            obs = observacion("adaptar_cv", False, cerrada, {"vacante_id": accion.args["vacante_id"]})
            return {"observaciones": state["observaciones"] + [obs], "pending_action": None, "resultado_hitl": "denegada"}
        return {"resultado_hitl": "autorizada"}

    def ruta_policy_intencion(state: ScoutState) -> str:
        if state["resultado_hitl"] == "autorizada":
            return "generar_cv"
        return "persistir" if state.get("pedido_explicito") else "decidir"

    def generar_cv(state: ScoutState) -> dict:
        accion = ProposedAction(**state["pending_action"])
        vacante_id = accion.args["vacante_id"]
        emitir("generar_cv", "Generando tu CV adaptado y revisándolo (puede tardar un poco)")
        registrado = ejecutar_efecto(state, accion, "adaptar_cv", {"vacante_id": vacante_id}, "borrador")
        metadata = registrado["metadata"]
        update = {
            "input_tokens": state["input_tokens"] + int(metadata.get("input_tokens", 0) or 0),
            "output_tokens": state["output_tokens"] + int(metadata.get("output_tokens", 0) or 0),
        }
        if not registrado["ok"]:
            obs = observacion("adaptar_cv", False, registrado["content"], metadata)
            return {**update, "observaciones": state["observaciones"] + [obs], "pending_action": None, "cv_action": None}

        borrador = deps.repo.ultimo_cv(deps.user_id, vacante_id, estado="borrador")
        cv_accion = build_action(
            tool_name="guardar_cv",
            args={"vacante_id": vacante_id, "version": borrador.version, "contenido": borrador.contenido},
            rationale="CV adaptado listo para tu revisión",
            evidence_used=metadata.get("problemas_pendientes", []),
            risk_level="medium",
        )
        trace(state, "cv_generated", vacante_id=vacante_id, version=borrador.version,
              vueltas=metadata.get("vueltas"), problemas_pendientes=len(metadata.get("problemas_pendientes", [])))
        return {**update, "cv_action": cv_accion.model_dump(), "cv_diff": None,
                "cv_advertencias": metadata.get("avisos", []),
                "cv_problemas": metadata.get("problemas_pendientes", []),
                "cv_sugerencias": metadata.get("sugerencias", [])}

    def ruta_generar(state: ScoutState) -> str:
        if state.get("cv_action"):
            return "revisar_cv"
        return "persistir" if state.get("pedido_explicito") else "decidir"

    # -- HITL 2: revisar el CV generado -------------------------------

    def revisar_cv(state: ScoutState) -> dict:
        accion = ProposedAction(**state["cv_action"])
        respuesta = interrupt({
            "tipo": "revisar_cv",
            "accion": accion.model_dump(),
            "problemas_pendientes": state.get("cv_problemas", []),
            "sugerencias": state.get("cv_sugerencias", []),
            "advertencias": state.get("cv_advertencias", []),
            # Qué cambió en la última edición del usuario (None si no editó).
            "diff": (state.get("cv_diff") or {}).get("texto"),
            "error": state.get("hitl_error"),
        })
        try:
            outcome = apply_human_decision(accion, respuesta, editable_fields={"contenido"})
        except (DecisionMismatchError, ValidationError, ValueError) as exc:
            return {"hitl_error": str(exc)[:200], "resultado_hitl": "invalida"}
        trace(state, "human_decision", decision=outcome.decision.decision, actor=outcome.decision.actor, pausa="revisar_cv",
              action_id=accion.action_id, proposal_version=accion.version, comment=outcome.decision.comment)
        diff = (
            diff_de_edicion(accion.args["contenido"], outcome.action.args["contenido"], accion.version)
            if outcome.status == "edited" else None
        )
        return {"resultado_hitl": outcome.status, "cv_action": outcome.action.model_dump(), "cv_diff": diff,
                "hitl_error": None, "segmento_inicio": time.time()}

    def ruta_revisar(state: ScoutState) -> str:
        return {"approved": "guardar_cv", "edited": "validar_edicion", "rejected": "descartar_cv"}.get(
            state["resultado_hitl"], "revisar_cv"
        )

    def validar_edicion_nodo(state: ScoutState) -> dict:
        """La edición del usuario se valida solo para avisar: no se bloquea ni se regenera."""
        accion = ProposedAction(**state["cv_action"])
        advertencias = validar_edicion(accion.args["contenido"], deps.memory.cargar_perfil(),
                                       deps.repo.obtener_vacante(accion.args["vacante_id"]))
        diff = state.get("cv_diff") or {}
        trace(state, "proposal_edited", action_id=accion.action_id, new_version=accion.version,
              advertencias=len(advertencias), lineas_agregadas=diff.get("agregadas", 0),
              lineas_quitadas=diff.get("quitadas", 0))
        return {"cv_advertencias": advertencias, "cv_problemas": [], "cv_sugerencias": []}

    def descartar_cv(state: ScoutState) -> dict:
        accion = ProposedAction(**state["cv_action"])
        borrador = deps.repo.ultimo_cv(deps.user_id, accion.args["vacante_id"], estado="borrador")
        if borrador:
            deps.repo.guardar_cv(deps.user_id, borrador, estado="descartado")
        obs = observacion("adaptar_cv", False, f"El usuario descartó el CV para {accion.args['vacante_id']}.",
                          {"vacante_id": accion.args["vacante_id"]})
        return {"observaciones": state["observaciones"] + [obs], "cv_action": None, "pending_action": None}

    def guardar_cv(state: ScoutState) -> dict:
        """Efecto del HITL 2: la tool `guardar_cv` pasa por el registry y la policy."""
        accion = ProposedAction(**state["cv_action"])
        vacante_id = accion.args["vacante_id"]
        ya_estaba = deps.repo.accion_ejecutada(accion.idempotency_key) is not None
        emitir("guardar_cv", "Guardando tu CV adaptado")
        result = ejecutar_efecto(state, accion, "guardar_cv", {
            "vacante_id": vacante_id, "contenido": accion.args["contenido"], "version_propuesta": accion.version,
        }, "final")
        if not result["ok"]:
            obs = observacion("guardar_cv", False, f"No se pudo guardar el CV: {result['content']}",
                              {"vacante_id": vacante_id})
            return {"observaciones": state["observaciones"] + [obs], "cv_action": None, "pending_action": None}
        if not ya_estaba:
            trace(state, "cv_saved", vacante_id=vacante_id, action_id=accion.action_id,
                  proposal_version=accion.version, cv_version=result["metadata"].get("cv_version"))
        obs = observacion("guardar_cv", True,
                          f"El usuario aprobó el CV adaptado para {vacante_id}: listo para descargar. "
                          "Su perfil y su CV original no cambian. No se envió ninguna postulación: "
                          "postularse lo hace el usuario.",
                          {"vacante_id": vacante_id, "cv_final": True, "decision_usuario": True})
        return {"observaciones": state["observaciones"] + [obs], "cv_action": None, "pending_action": None}

    def ruta_post_cv(state: ScoutState) -> str:
        return "persistir" if state.get("pedido_explicito") else "decidir"

    # -- 3. Persistencia ---------------------------------------------

    def persistir(state: ScoutState) -> dict:
        decision = state.get("decision") or {}
        answer = state.get("answer") or decision.get("final_answer")
        stop_reason = state.get("stop_reason") or ("final_answer" if decision.get("action") == "final" else "completed")
        observaciones = state.get("observaciones") or []
        if not answer and state.get("pedido_explicito") and observaciones:
            # En un pedido explícito, la respuesta es cómo terminó esa acción (incluido el motivo si falló).
            answer = observaciones[-1]["content"]
        if not answer and stop_reason in _MOTIVO_DEL_CORTE:
            evaluadas = resumen_de_evaluadas(observaciones, deps.repo.obtener_vacante)
            if evaluadas:
                cierre = f"\n\n{evaluadas}"
            elif fuentes_sin_respuesta(observaciones):
                # Un error de las fuentes nunca se presenta como "no hay vacantes" ni como un pedido mal hecho.
                cierre = (" No pude consultar las fuentes de vacantes: es un error de conexión, no que no haya "
                          "vacantes. Probá de nuevo en un rato.")
            else:
                cierre = " Todavía no había evaluado ninguna vacante: probá reformular el pedido."
            answer = _MOTIVO_DEL_CORTE[stop_reason] + cierre
        if not answer:
            answer = "Listo."
        trace(state, "run_completed", stop_reason=stop_reason, steps=state.get("step", 0),
              tool_calls=state.get("tool_calls", 0), input_tokens=state.get("input_tokens", 0),
              output_tokens=state.get("output_tokens", 0), costo_usd=costo_del_pedido(state))
        # Costo del pedido guardado con el run: el panel y la barra lateral lo leen sin releer la traza.
        deps.repo.cerrar_run(state.get("run_id", "?"), input_tokens=state.get("input_tokens", 0),
                             output_tokens=state.get("output_tokens", 0), costo_usd=costo_del_pedido(state),
                             stop_reason=stop_reason)
        return {"answer": answer, "stop_reason": stop_reason}

    def con_seguimiento(nombre: str, nodo):
        """Envuelve un nodo para que cuente su ciclo de vida.

        Corriendo → hecho, o esperando (si pausa con `interrupt`) o error. Cada cambio va en vivo
        al panel y queda en la traza, así el grafo se puede redibujar después. Solo observa.
        """
        def envuelto(state: ScoutState):
            trace(state, "node_started", node=nombre)
            emitir_evento("nodo", nodo=nombre, estado="corriendo")
            try:
                salida = nodo(state)
            except GraphInterrupt:
                trace(state, "node_waiting", node=nombre)
                emitir_evento("nodo", nodo=nombre, estado="esperando")
                raise
            except Exception as exc:
                trace(state, "node_failed", node=nombre, error_type=type(exc).__name__)
                emitir_evento("nodo", nodo=nombre, estado="error", error=type(exc).__name__)
                raise
            trace(state, "node_completed", node=nombre)
            emitir_evento("nodo", nodo=nombre, estado="hecho")
            return salida

        envuelto.__name__ = nombre
        return envuelto

    builder = StateGraph(ScoutState)
    for nombre, nodo in [
        ("preparar", preparar), ("decidir", decidir), ("ejecutar_tool", ejecutar_tool),
        ("pedido_explicito", pedido_explicito), ("aprobar_intencion", aprobar_intencion),
        ("rechazar_propuesta", rechazar_propuesta), ("policy_intencion", policy_intencion),
        ("generar_cv", generar_cv), ("revisar_cv", revisar_cv), ("validar_edicion", validar_edicion_nodo),
        ("descartar_cv", descartar_cv), ("guardar_cv", guardar_cv), ("persistir", persistir),
    ]:
        builder.add_node(nombre, con_seguimiento(nombre, nodo))

    builder.add_edge(START, "preparar")
    builder.add_conditional_edges("preparar", ruta_preparar, ["persistir", "pedido_explicito", "decidir"])
    builder.add_conditional_edges("decidir", ruta_decidir, ["persistir", "ejecutar_tool"])
    builder.add_conditional_edges("ejecutar_tool", ruta_ejecutar, ["aprobar_intencion", "decidir"])
    builder.add_edge("pedido_explicito", "policy_intencion")
    builder.add_conditional_edges("aprobar_intencion", ruta_aprobar,
                                  ["policy_intencion", "rechazar_propuesta", "aprobar_intencion"])
    builder.add_edge("rechazar_propuesta", "decidir")
    builder.add_conditional_edges("policy_intencion", ruta_policy_intencion, ["generar_cv", "decidir", "persistir"])
    builder.add_conditional_edges("generar_cv", ruta_generar, ["revisar_cv", "decidir", "persistir"])
    builder.add_conditional_edges("revisar_cv", ruta_revisar,
                                  ["guardar_cv", "validar_edicion", "descartar_cv", "revisar_cv"])
    builder.add_edge("validar_edicion", "revisar_cv")
    builder.add_conditional_edges("descartar_cv", ruta_post_cv, ["decidir", "persistir"])
    builder.add_conditional_edges("guardar_cv", ruta_post_cv, ["decidir", "persistir"])
    builder.add_edge("persistir", END)

    return builder.compile(checkpointer=checkpointer)
