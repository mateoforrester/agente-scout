"""Inspección de lo que hace Scout: traza, state, memoria y contexto en forma legible.

Lo usan el panel "🔍 Qué está haciendo Scout" de la interfaz y `scripts/inspeccionar.py`.
Solo lee: la traza JSONL (event log, C11 p7), el checkpoint del pedido (State, C11 p5),
la memoria confirmada (C10) y el uso del contexto que registra cada decisión (DoD de C10:
poder inspeccionar qué entró al contexto). Los datos de contacto nunca se muestran.
"""

from __future__ import annotations

import json
from typing import Any

from .agent.progreso import motivo_skill
from .observability import costo_usd
from .pii import NOMBRES


def ultimo_run(repo, user_id: str, conv_id: str | None = None) -> str | None:
    """Último pedido del usuario (de una conversación, si se indica)."""
    runs = repo.listar_runs(user_id, conv_id=conv_id, limite=1)
    return runs[0] if runs else None


def eventos_del_run(traces, run_id: str) -> list[dict]:
    return traces.read_all(run_id=run_id)


def _detalle(evento: dict) -> str:
    p, nombre = evento["payload"], evento["event"]
    if nombre == "run_started":
        return f'"{p.get("objetivo")}"'
    if nombre == "skill_selected":
        return f'eligió la skill {p["skill"]} v{p["version"]} · {motivo_skill(p["reason"])}'
    if nombre == "decision":
        d, c = p["decision"], p.get("contexto", {})
        accion = d.get("tool_name") or "respuesta final"
        return (f'paso {p["step"]}: {accion} {json.dumps(d.get("arguments") or {}, ensure_ascii=False)[:90]} '
                f'· contexto {c.get("used_input_tokens")}/{c.get("input_budget_tokens")} tokens')
    if nombre == "observation":
        m = p.get("metadata", {})
        partes = [f'{p["tool"]}: {"ok" if p["ok"] else "error"}']
        if m.get("authorized") is False:
            partes.append(f'no autorizada ({m.get("authorization_reason")})')
        if m.get("error_code"):
            partes.append(f'código {m["error_code"]}')
        if p["tool"] == "buscar_vacantes":
            fuentes = ", ".join(f'{f["fuente"]} {f["cantidad"]}' for f in m.get("fuentes", []))
            partes.append(f'{len(m.get("vacante_ids", []))} para evaluar, {len(m.get("descartadas", []))} '
                          f'descartadas ({fuentes})')
        if p["tool"] == "evaluar_fit":
            partes.append(", ".join(f'{r["fit"]}% {r["recomendacion"]}' for r in m.get("resultados", [])))
        return " · ".join(partes)
    if nombre == "skill_body_load":
        return f'cargó las instrucciones de {p.get("skill", "")}'
    if nombre == "skill_resource_load":
        return f'leyó {p.get("resource", "")}'
    if nombre == "run_completed":
        return (f'{p.get("stop_reason")} · {p.get("steps")} pasos · {p.get("input_tokens")}/{p.get("output_tokens")} '
                f'tokens · {_usd(p.get("costo_usd"))}')
    if nombre in _OPERACIONES:
        return _detalle_de_operacion(nombre, p)
    resto = {k: v for k, v in p.items() if k not in ("thread_id", "args_hash")}
    return json.dumps(resto, ensure_ascii=False)[:160]


def _usd(valor: float | None) -> str:
    """Como el resto de la pantalla (`app/formato.usd`): "USD 0,0003"."""
    if valor is None:
        return "USD –"
    if valor == 0:
        return "USD 0"
    texto = f"{valor:.4f}".rstrip("0").rstrip(".") if valor >= 0.0001 else f"{valor:.6f}"
    return f"USD {texto.replace('.', ',')}"


_NOMBRE_PREFERENCIA = {"modalidad": "modalidad", "sueldo_minimo": "sueldo mínimo", "moneda": "moneda",
                       "pais_residencia": "país", "roles_buscados": "roles", "seniority_buscado": "seniority",
                       "sectores_evitar": "sectores a evitar", "otras_restricciones": "otras restricciones"}

_VERBO = {"approve": "aprobó", "reject": "rechazó", "edit": "editó"}
_QUE_SE_DECIDIO = {"aprobar_intencion": "adaptar el CV", "revisar_cv": "el CV adaptado"}


def _decision_humana(p: dict) -> str:
    """"aprobó adaptar el CV", "editó el CV adaptado", "pidió adaptar el CV (botón)"."""
    if p.get("origin") == "explicit_request":
        return "pidió adaptar el CV (botón)"
    verbo = _VERBO.get(p.get("decision"), p.get("decision"))
    que = _QUE_SE_DECIDIO.get(p.get("pausa"))  # trazas viejas no tienen la pausa
    return f"{verbo} {que}" if que else verbo


# Operaciones fuera del agente (chat.py · `_operacion`): solo conteos y resultados, nunca contenido.
_OPERACIONES = {"cv_procesado", "perfil_confirmado", "vacante_pegada", "feedback", "preference_proposed",
                "preference_saved", "preference_declined"}


def _uso(p: dict) -> str:
    """"2.1k→800 tokens · USD 0,0004 · 3,2 s", si hubo modelo."""
    partes = []
    if p.get("input_tokens") or p.get("output_tokens"):
        partes.append(f'{p.get("input_tokens", 0)}→{p.get("output_tokens", 0)} tokens · {_usd(p.get("costo_usd"))}')
    if p.get("ms") is not None:
        partes.append(f'{p["ms"]} ms')
    return " · ".join(partes)


def _detalle_de_operacion(nombre: str, p: dict) -> str:
    resultado = p.get("resultado")
    if nombre == "cv_procesado":
        if resultado == "ilegible":
            return f'el archivo ({p.get("formato")}) no tiene texto legible: no se llamó al modelo'
        if resultado == "error":
            return f'Gemini no respondió ({p.get("error_type")}): no se armó el perfil · {_uso(p)}'
        ocultos = ", ".join(f"{NOMBRES.get(k, k)} {v}" for k, v in (p.get("datos_ocultados") or {}).items())
        return (f'leyó el CV ({p.get("formato")}) · ocultó antes del modelo: {ocultos or "nada"} · extrajo '
                f'{p.get("habilidades")} habilidades y {p.get("experiencias")} experiencias · {_uso(p)}')
    if nombre == "perfil_confirmado":
        prefs = ", ".join(_NOMBRE_PREFERENCIA.get(k, k) for k in p.get("preferencias") or []) or "ninguna"
        origen = "editaste y confirmaste tu perfil" if p.get("desde") == "edicion" else "confirmaste tu perfil"
        return (f'{origen}: se guardó en la memoria ({p.get("habilidades")} habilidades, {p.get("experiencias")} '
                f'experiencias; preferencias: {prefs})')
    if nombre == "feedback":
        return (("👍 te interesa " if p.get("interes") else "👎 no te interesa ") + str(p.get("vacante_id"))
                + (" (con motivo)" if p.get("con_motivo") else ""))
    if nombre == "preference_proposed":
        return f'propuso guardar una preferencia de {_NOMBRE_PREFERENCIA.get(p.get("campo"), p.get("campo"))}'
    if nombre in ("preference_saved", "preference_declined"):
        campo = _NOMBRE_PREFERENCIA.get(p.get("campo"), p.get("campo"))
        return (f'guardó la preferencia de {campo} en la memoria (Write Gate)' if nombre == "preference_saved"
                else f'no guardó la preferencia de {campo}: fue solo esa vez')
    if resultado == "error":
        return f'Gemini no respondió ({p.get("error_type")}): no se registró la vacante · {_uso(p)}'
    ev = p.get("evaluacion") or {}
    evaluacion = (f'{ev.get("fit")}%, {ev.get("recomendacion")}' if ev.get("fit") is not None
                  else ev.get("status") or "sin evaluar")
    return f'extrajo la vacante y la evaluó con evaluar_fit: {evaluacion} · {_uso(p)}'


# Quién protagoniza cada evento (la columna "actor" de la traza en vivo, como R-A y el laboratorio de C13).
_ACTOR = {
    "run_started": "pedido", "run_completed": "pedido", "skill_selected": "código", "skill_body_load": "skill",
    "skill_resource_load": "skill", "approval_requested": "agente", "human_decision": "vos",
    "policy_authorized": "policy", "policy_denied": "policy", "proposal_edited": "vos", "cv_generated": "adaptar_cv",
    "cv_saved": "guardar_cv", "repeated_call": "código", "budget_exhausted": "código", "decision_error": "modelo",
    "revalidation": "código", "revalidation_skipped": "código", "vacancy_closed": "código",
    "cv_procesado": "carga del CV", "perfil_confirmado": "vos", "vacante_pegada": "vacante pegada",
    "feedback": "vos", "preference_proposed": "código", "preference_saved": "vos", "preference_declined": "vos",
}
_NODO = {"node_started": ("empezó", "info"), "node_completed": ("terminó", "ok"),
         "node_waiting": ("esperando tu decisión", "pausa"), "node_failed": ("falló", "error")}


def _fila(evento: dict) -> dict:
    """Una fila legible: quién, qué y un detalle corto; `datos` va al desplegable (▸)."""
    p, nombre = evento["payload"], evento["event"]
    hora = evento.get("timestamp", "")[11:19]
    instante = evento.get("timestamp")
    if nombre in _NODO:
        texto, nivel = _NODO[nombre]
        return {"hora": hora, "instante": instante, "actor": p.get("node", "?"), "evento": nombre, "detalle": texto,
                "nivel": nivel, "datos": None}
    if nombre == "decision":
        d = p["decision"]
        accion = d.get("tool_name") or "responder y terminar"
        partes = [f'paso {p["step"]} → {accion}']
        if p.get("input_tokens") or p.get("output_tokens"):
            partes.append(f'{p.get("input_tokens", 0)}→{p.get("output_tokens", 0)} tokens')
        if p.get("ms") is not None:
            partes.append(f'{p["ms"]} ms')
        actor = p.get("modelo") if p.get("decidido_por") == "modelo" else "guion"
        return {"hora": hora, "instante": instante, "actor": actor or "modelo", "evento": nombre,
                "detalle": " · ".join(partes), "nivel": "info", "datos": d.get("arguments") or None}
    if nombre == "observation":
        m = p.get("metadata", {})
        nivel = "ok" if p["ok"] else "error"
        return {"hora": hora, "instante": instante, "actor": p["tool"], "evento": nombre,
                "detalle": ("devolvió " if p["ok"] else "") + _detalle(evento).split(": ", 1)[-1], "nivel": nivel,
                "datos": {"argumentos": p.get("arguments"),
                          "resultado": {k: v for k, v in m.items() if k not in ("attempt", "kind", "tool")}}}
    nivel = "error" if nombre in ("policy_denied", "decision_error", "vacancy_closed") else \
        "pausa" if nombre == "approval_requested" else "info"
    if nombre in _OPERACIONES:
        nivel = "ok" if p.get("resultado") == "ok" else "error"
    return {"hora": hora, "instante": instante, "actor": _ACTOR.get(nombre, "agente"), "evento": nombre,
            "detalle": _detalle(evento), "nivel": nivel, "datos": None}


def traza_legible(eventos: list[dict]) -> list[dict]:
    """Una fila por evento: hora, actor, evento, detalle corto, nivel (ok/error/pausa/info) y datos."""
    return [_fila(e) for e in eventos]


# ---------------------------------------------------------------------------
# Panel en vivo: grafo, llamadas al modelo, resumen y clases (solo leen eventos: no deciden nada)
# ---------------------------------------------------------------------------

_ESTADO_DE_EVENTO = {"node_started": "corriendo", "node_completed": "hecho", "node_waiting": "esperando",
                     "node_failed": "error"}


def estado_del_grafo(eventos: list[dict], *, nodos: list[str], proximos: list[str] | None = None) -> dict:
    """Color de cada nodo del grafo según lo que pasó (leyenda del laboratorio de C13).

    Returns:
        `{"nodos": {nombre: corriendo|hecho|esperando|error|sin_ejecutar}, "aristas": [[a, b], ...]}`;
        las aristas son las que se recorrieron, en orden.
    """
    estado = {nombre: "sin_ejecutar" for nombre in nodos}
    recorridas: list[list[str]] = []
    anterior = None
    for evento in eventos:
        nuevo = _ESTADO_DE_EVENTO.get(evento["event"])
        if nuevo is None:
            continue
        nodo = evento["payload"].get("node")
        if nodo not in estado:
            continue
        if evento["event"] == "node_started":
            if anterior and anterior != nodo and [anterior, nodo] not in recorridas:
                recorridas.append([anterior, nodo])
            anterior = nodo
        estado[nodo] = nuevo
    # Un nodo que quedó "corriendo" sin un pedido activo se cortó a mitad (caída): se ve como error.
    if not proximos:
        estado = {n: ("error" if e == "corriendo" else e) for n, e in estado.items()}
    return {"nodos": estado, "aristas": recorridas}


def llamadas_al_modelo(eventos: list[dict]) -> list[dict]:
    """Cada decisión del agente: qué modelo, qué eligió, tokens y milisegundos."""
    return [
        {"paso": p["step"], "modelo": p.get("modelo", "?"), "decidido_por": p.get("decidido_por", "modelo"),
         "eligio": p["decision"].get("tool_name") or "responder y terminar",
         "tokens_entrada": p.get("input_tokens", 0), "tokens_salida": p.get("output_tokens", 0), "ms": p.get("ms")}
        for p in (e["payload"] for e in eventos if e["event"] == "decision")
    ]


# Clases del curso que se ven en un pedido (los chips del laboratorio de C13).
CLASES = ("C9 Tools", "C10 Skills y memoria", "C11 HITL", "C12 Generador–Revisor", "C13 Fuentes", "C14 API")


def clases_en_uso(eventos: list[dict]) -> dict[str, bool]:
    """Qué conceptos del curso se usaron de verdad en este pedido (los chips se iluminan)."""
    nombres = [e["event"] for e in eventos]
    tools = {e["payload"].get("tool") for e in eventos if e["event"] == "observation"}
    return {
        "C9 Tools": bool(tools),
        "C10 Skills y memoria": "skill_selected" in nombres,
        "C11 HITL": any(n in nombres for n in ("approval_requested", "node_waiting", "human_decision")),
        "C12 Generador–Revisor": "cv_generated" in nombres or any(
            e["event"] == "execution_started" and e["payload"].get("tool") == "adaptar_cv" for e in eventos),
        "C13 Fuentes": "buscar_vacantes" in tools,
        "C14 API": True,  # todo pedido de la interfaz pasa por la API
    }


def decidido_por(eventos: list[dict]) -> list[dict]:
    """Quién decidió cada cosa del pedido: código (skill), modelo (tools) o vos (pausas)."""
    lineas = []
    for e in eventos:
        p = e["payload"]
        if e["event"] == "skill_selected":
            lineas.append({"quien": "código", "que": f'eligió la skill {p["skill"]} v{p["version"]} ({motivo_skill(p["reason"])})'})
        elif e["event"] == "decision":
            quien = "modelo" if p.get("decidido_por") == "modelo" else "guion"
            lineas.append({"quien": quien, "que": f'eligió {p["decision"].get("tool_name") or "responder"}'})
        elif e["event"] == "human_decision":
            lineas.append({"quien": "vos", "que": _decision_humana(p)})
        elif e["event"] == "node_waiting":
            lineas.append({"quien": "vos", "que": "tiene que decidir (pausa)"})
    return lineas


def resumen_del_pedido(eventos: list[dict], estado: dict | None) -> dict:
    """La línea de arriba del panel: cuántas decisiones del modelo, tools, pausas, costo y duración."""
    tiempos = [e.get("timestamp", "") for e in eventos if e.get("timestamp")]
    segundos = None
    if len(tiempos) >= 2:
        from datetime import datetime

        segundos = round((datetime.fromisoformat(tiempos[-1]) - datetime.fromisoformat(tiempos[0])).total_seconds(), 1)
    esperando = bool(eventos) and eventos[-1]["event"] == "node_waiting"
    return {
        "llamadas_modelo": sum(1 for e in eventos if e["event"] == "decision"),
        "tools": sum(1 for e in eventos if e["event"] == "observation"),
        "pausas": sum(1 for e in eventos if e["event"] == "node_waiting"),
        "tokens": (estado or {}).get("tokens"),
        "costo_usd": (estado or {}).get("costo_usd"),
        "segundos": segundos,
        "estado": "esperando" if esperando else ("terminado" if any(e["event"] == "run_completed" for e in eventos)
                                                 else "en curso"),
    }


def estado_legible(estado: dict, *, input_usd_per_million: float = 0.0, output_usd_per_million: float = 0.0) -> dict:
    """Resumen del checkpoint de un pedido (lo que devuelve `ScoutAgent.estado`)."""
    valores, proximos = estado.get("values", {}), estado.get("next", [])
    tokens_in, tokens_out = valores.get("input_tokens", 0) or 0, valores.get("output_tokens", 0) or 0
    pendiente = valores.get("cv_action") or valores.get("pending_action")
    if pendiente:
        args = {k: (v[:60] + "…" if isinstance(v, str) and len(v) > 60 else v) for k, v in pendiente["args"].items()}
        pendiente = {"tool": pendiente["tool_name"], "versión": pendiente["version"], "args": args}
    return {
        "objetivo": valores.get("objetivo"),
        "proximo_nodo": ", ".join(proximos) or "terminado",
        "esperando": "tu decisión" if any(n in ("aprobar_intencion", "revisar_cv") for n in proximos) else None,
        "pasos": valores.get("step", 0),
        "tool_calls": valores.get("tool_calls", 0),
        "tokens": f"{tokens_in} / {tokens_out}",
        "costo_usd": costo_usd(tokens_in, tokens_out, input_usd_per_million=input_usd_per_million,
                               output_usd_per_million=output_usd_per_million),
        "stop_reason": valores.get("stop_reason"),
        "accion_pendiente": pendiente,
        "observaciones": [f'{o["tool"]} ({"ok" if o["ok"] else "error"}): {o["content"][:120]}'
                          for o in valores.get("observaciones", [])],
    }


def memoria_legible(memory) -> list[dict]:
    """Cada recuerdo con su origen, estado y vencimiento. El contacto del perfil se oculta."""
    filas = []
    for item in memory.historial():
        valor: Any = item["value"]
        if item["key"] == "perfil" and isinstance(valor, dict):
            valor = {
                "nombre": valor.get("nombre"), "seniority": valor.get("seniority"),
                "habilidades": len(valor.get("skills", [])),
                "experiencias": [f"{e['rol']} · {e['empresa']}" for e in valor.get("experiencias", [])],
                "contacto": "[oculto]" if valor.get("contacto") else None,
            }
        filas.append({
            "estado": item["status"], "tipo": item["kind"], "clave": item["key"],
            "valor": json.dumps(valor, ensure_ascii=False), "origen": item["source"],
            "vence": (item.get("expires_at") or "-")[:10],
        })
    return filas


def contexto_del_ultimo_paso(eventos: list[dict]) -> dict | None:
    """Qué entró al contexto del agente en su última decisión y cuánto ocupó cada sección."""
    decisiones = [e for e in eventos if e["event"] == "decision"]
    if not decisiones:
        return None
    contexto = decisiones[-1]["payload"].get("contexto", {})
    return {
        "paso": decisiones[-1]["payload"].get("step"),
        "usados": contexto.get("used_input_tokens"),
        "presupuesto": contexto.get("input_budget_tokens"),
        "secciones": [{"sección": i["name"], "tokens": i["tokens"], "recortada": i["truncated"]}
                      for i in contexto.get("items", [])],
        "descartadas": [d["name"] for d in contexto.get("dropped", [])],
    }
