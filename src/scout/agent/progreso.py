"""Progreso en vivo del agente: qué está haciendo **mientras** trabaja.

Mismo mecanismo que `app/events.py` del agente de referencia del curso (`agente_c13`, C12-C13):
los nodos emiten eventos con `get_stream_writer()` de LangGraph y quien corre el grafo con
`stream_mode="custom"` los recibe al instante (la UI los muestra, la API los manda por SSE).

- Con `graph.invoke` (tests, scripts) no hay nadie escuchando: emitir no hace nada.
- Son eventos **para mostrar**, no el event log: lo que queda registrado es la traza JSONL
  (C11 p7). Por eso llevan textos cortos y **nunca datos personales** (ni CV, ni contacto).
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from langgraph.config import get_stream_writer


def emitir(etapa: str, mensaje: str, **detalle: Any) -> None:
    """Publica un evento de progreso si el grafo se está corriendo en modo stream."""
    try:
        writer = get_stream_writer()
    except RuntimeError:  # fuera de un nodo de LangGraph
        return
    writer({"etapa": etapa, "mensaje": mensaje, "hora": datetime.now(timezone.utc).isoformat(), **detalle})


# Qué se muestra antes de ejecutar cada tool (sin datos personales).
def mensaje_de_tool(tool: str, argumentos: dict) -> str:
    if tool == "buscar_vacantes":
        consulta = str(argumentos.get("consulta") or "").strip()[:60]
        return f"Buscando vacantes{f': {consulta}' if consulta else ''}"
    if tool == "evaluar_fit":
        cantidad = len(argumentos.get("vacante_ids") or [])
        return f"Evaluando {cantidad} vacante{'s' if cantidad != 1 else ''} contra tu perfil"
    if tool == "analizar_vacante_profundo":
        return "Leyendo la vacante completa para buscar el dato que falta"
    if tool == "proponer_adaptar_cv":
        return "Preparando la propuesta de adaptar tu CV"
    return f"Usando {tool}"
