"""Progreso en vivo del agente: qué está haciendo **mientras** trabaja.

Los nodos emiten eventos con `get_stream_writer()` de LangGraph y quien corre el grafo con
`stream_mode="custom"` los recibe al instante (la UI los muestra, la API los manda por SSE).

- Con `graph.invoke` (tests, scripts) no hay nadie escuchando: emitir no hace nada.
- Son eventos **para mostrar**, no el event log: lo que queda registrado es la traza JSONL.
Por eso llevan textos cortos y **nunca datos personales** (ni CV, ni contacto).
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from langgraph.config import get_stream_writer


def _publicar(datos: dict) -> None:
    try:
        writer = get_stream_writer()
    except RuntimeError:  # fuera de un nodo de LangGraph
        return
    writer({"hora": datetime.now(timezone.utc).isoformat(), **datos})


def emitir(etapa: str, mensaje: str, **detalle: Any) -> None:
    """Un aviso legible para el recuadro de progreso ("Buscando vacantes…")."""
    _publicar({"tipo": "progreso", "etapa": etapa, "mensaje": mensaje, **detalle})


def emitir_evento(tipo: str, **datos: Any) -> None:
    """Un hecho para el panel en vivo.

    Tipos: `nodo` (corriendo / hecho / esperando / error), `skill` (qué skill eligió el código),
    `modelo` (cada decisión del modelo, con tokens y ms) y `tool` (inicio y fin de cada tool).
    """
    _publicar({"tipo": tipo, **datos})


# Por qué el código eligió la skill (el `reason` de `SkillLoader.choose`), en palabras.
_MOTIVOS_SKILL = {
    "selected": "por las señales del pedido",
    "pedido_explicito": "por el botón Adaptar CV",
    "fallback:no_candidate": "por defecto: el pedido no coincidió con ninguna",
    "fallback:low_confidence": "por defecto: coincidencia débil",
    "fallback:ambiguous": "por defecto: el pedido coincidía con más de una",
}


def motivo_skill(reason: str | None) -> str:
    return _MOTIVOS_SKILL.get(reason or "", reason or "sin motivo")


# Qué se muestra antes de ejecutar cada tool (sin datos personales).
def mensaje_de_tool(tool: str, argumentos: dict, *, reutilizadas: int = 0) -> str:
    if tool == "buscar_vacantes":
        consulta = str(argumentos.get("consulta") or "").strip()[:60]
        return f"Buscando vacantes{f': {consulta}' if consulta else ''}"
    if tool == "evaluar_fit":
        cantidad = len(argumentos.get("vacante_ids") or [])
        nuevas = cantidad - reutilizadas
        if not reutilizadas:
            return f"Evaluando {cantidad} vacante{'s' if cantidad != 1 else ''} contra tu perfil"
        if not nuevas:
            if cantidad == 1:
                return "Revisando la vacante que ya habías evaluado (no hace falta evaluarla de nuevo)"
            return f"Revisando {cantidad} vacantes que ya habías evaluado (no hace falta evaluarlas de nuevo)"
        ya = "1 ya estaba evaluada" if reutilizadas == 1 else f"{reutilizadas} ya estaban evaluadas"
        return f"Evaluando {nuevas} vacante{'s' if nuevas != 1 else ''} nueva{'s' if nuevas != 1 else ''} ({ya})"
    if tool == "analizar_vacante_profundo":
        return "Leyendo la vacante completa para buscar el dato que falta"
    if tool == "proponer_adaptar_cv":
        return "Preparando la propuesta de adaptar tu CV"
    return f"Usando {tool}"
