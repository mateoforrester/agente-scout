"""Contexto del agente en cada paso (context engineering).

Lo que el agente lee para decidir el próximo paso se arma con `ContextBuilder`, con
presupuesto por sección, en este orden:

    reglas (system prompt) → skill cargada → memoria (perfil, preferencias, la vacante que nombró
    el usuario, vacantes ya evaluadas, vacantes por evaluar de la última búsqueda) → resumen de la conversación →
    mensajes recientes → pedido actual → observaciones de este pedido

- **Obligatorias**: skill, perfil y pedido. Si no entran, falla: es preferible a mandar un
  contexto que viola el contrato.
- **Opcionales con tope**: preferencias, vacantes evaluadas y por evaluar, conversación y observaciones
  viejas. Si no entran, se descartan y queda registrado (`dropped`).
- **Context rot**: las observaciones recientes van completas; las viejas se
  compactan a una línea y se deduplican. Las decisiones del usuario (un rechazo, con su
  motivo) nunca se compactan: son estado que el agente no puede perder.

Las reglas viven en el system prompt del decider (`SYSTEM_AGENTE`), no en esta función.
"""

from __future__ import annotations

import re
from typing import Any
import unicodedata

from ..context import ContextBuilder, deduplicate_text_blocks

# Palabras que no distinguen una vacante de otra: no alcanzan para decir que el usuario la nombró.
_GENERICAS = {
    "servicios", "service", "services", "group", "grupo", "company", "compania", "tech", "technologies",
    "tecnologia", "solutions", "soluciones", "consulting", "consultora", "labs", "inc", "llc", "ltd",
    "srl", "sas", "the", "and", "para", "con", "del", "los", "las", "senior", "junior", "semi", "lead",
    "remoto", "remote", "hibrido", "hybrid", "presencial",
}


def _palabras(texto: str) -> set[str]:
    sin_tildes = "".join(c for c in unicodedata.normalize("NFD", texto.casefold()) if unicodedata.category(c) != "Mn")
    return {p for p in re.findall(r"[a-z0-9]+", sin_tildes) if len(p) >= 3 and p not in _GENERICAS}


def vacantes_nombradas(pedido: str, vacantes: list) -> list:
    """Las vacantes ya evaluadas que el pedido nombra por empresa o por puesto, en el mismo orden.

    "Adaptame el CV para la de Puerto Sur" → la de la empresa Puerto Sur. Encontrar un nombre en
    una lista lo hace el código, que no se equivoca; así el agente no depende de leerla bien.
    Coincide por empresa si el pedido trae una palabra distintiva de la empresa, o por puesto si
    trae dos palabras del título (o la única que tiene, como "Recepcionista").
    """
    palabras_pedido = _palabras(pedido)
    nombradas = []
    for vacante in vacantes:
        empresa = _palabras(vacante.empresa or "")
        titulo = _palabras(vacante.titulo or "")
        por_empresa = bool(empresa & palabras_pedido)
        por_puesto = bool(titulo) and len(titulo & palabras_pedido) >= min(2, len(titulo))
        if por_empresa or por_puesto:
            nombradas.append(vacante)
    return nombradas

PRESUPUESTO_TOKENS = 6000
RESERVA_SALIDA_TOKENS = 1000
# Observaciones que van completas; las anteriores se compactan.
OBSERVACIONES_RECIENTES = 4
CARACTERES_POR_OBSERVACION_VIEJA = 160


def _linea(numero: int, observacion: dict) -> str:
    estado = "OK" if observacion["ok"] else "ERROR"
    return f"{numero}. [{observacion['tool']}] {estado}: {observacion['content']}"


def _es_decision_del_usuario(observacion: dict) -> bool:
    metadata = observacion.get("metadata") or {}
    return bool(metadata.get("rechazada") or metadata.get("decision_usuario"))


def bloques_de_observaciones(observaciones: list[dict]) -> tuple[str, str]:
    """Separa las observaciones en (viejas compactadas, recientes completas).

    Returns:
        Dos textos. Las decisiones del usuario van siempre en el bloque de recientes,
        completas, aunque sean viejas.
    """
    corte = max(0, len(observaciones) - OBSERVACIONES_RECIENTES)
    viejas, recientes = [], []
    for numero, observacion in enumerate(observaciones, start=1):
        if numero > corte or _es_decision_del_usuario(observacion):
            recientes.append(_linea(numero, observacion))
        else:
            linea = _linea(numero, observacion)
            if len(linea) > CARACTERES_POR_OBSERVACION_VIEJA:
                linea = linea[:CARACTERES_POR_OBSERVACION_VIEJA].rstrip() + "…"
            viejas.append(linea)
    return "\n".join(deduplicate_text_blocks(viejas)), "\n".join(recientes)


def armar_contexto_agente(
    *,
    secciones: dict[str, str],
    objetivo: str,
    observaciones: list[dict],
    presupuesto_tokens: int = PRESUPUESTO_TOKENS,
    reserva_salida_tokens: int = RESERVA_SALIDA_TOKENS,
) -> dict[str, Any]:
    """Arma el contexto del paso.

    Args:
        secciones: Lo fijo del pedido, calculado en `preparar`: `skill_titulo`, `skill`,
            `perfil`, `preferencias`, `vacante_nombrada`, `vacantes_evaluadas`, `vacantes_pendientes`,
            `conversacion_resumen`,
            `conversacion_reciente` (las opcionales pueden faltar o venir vacías).
        objetivo: Pedido actual del usuario.
        observaciones: Lo que pasó en este pedido (resultados de tools y decisiones).

    Returns:
        El resultado de `ContextBuilder.build()`: texto, secciones incluidas y descartadas,
        tokens usados. Sirve para inspeccionar el contexto.
    """
    builder = ContextBuilder(total_budget_tokens=presupuesto_tokens, reserve_output_tokens=reserva_salida_tokens)

    def opcional(nombre: str, clave: str, prioridad: int, tope: int) -> None:
        texto = secciones.get(clave)
        if texto:
            builder.add(nombre, texto, priority=prioridad, max_tokens=tope)

    builder.add(secciones.get("skill_titulo", "Skill"), secciones["skill"], priority=10, required=True, max_tokens=1500)
    builder.add("Perfil", secciones["perfil"], priority=10, required=True, max_tokens=800)
    opcional("Preferencias", "preferencias", 9, 600)
    opcional("Vacante que nombró el usuario", "vacante_nombrada", 9, 300)
    opcional("Vacantes evaluadas recientes", "vacantes_evaluadas", 7, 800)
    opcional("Vacantes por evaluar de la última búsqueda", "vacantes_pendientes", 7, 600)
    opcional("Resumen de la conversación", "conversacion_resumen", 4, 400)
    opcional("Mensajes recientes", "conversacion_reciente", 6, 800)
    builder.add("Pedido del usuario", objetivo, priority=10, required=True, max_tokens=300)

    viejas, recientes = bloques_de_observaciones(observaciones)
    if viejas:
        builder.add("Lo que pasó antes en este pedido (resumido)", viejas, priority=5, max_tokens=600)
    builder.add("Lo último que pasó en este pedido",
                recientes or "Todavía no ejecutaste ninguna tool.", priority=9, max_tokens=1600)
    return builder.build(orden="insercion")


def resumen_para_traza(contexto: dict[str, Any]) -> dict[str, Any]:
    """Uso del contexto por sección, sin el texto (para la traza `decision`)."""
    return {
        "used_input_tokens": contexto["used_input_tokens"],
        "input_budget_tokens": contexto["input_budget_tokens"],
        "items": [
            {"name": item["name"], "tokens": item["tokens"], "truncated": item["truncated"]}
            for item in contexto["items"]
        ],
        "dropped": [{"name": item["name"], "reason": item["reason"]} for item in contexto["dropped"]],
    }
