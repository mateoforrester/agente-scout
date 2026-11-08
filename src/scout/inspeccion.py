"""Inspección de lo que hace Scout: traza, state, memoria y contexto en forma legible.

Lo usan el panel "🔍 Qué está haciendo Scout" de la interfaz y `scripts/inspeccionar.py`.
Solo lee: la traza JSONL (event log, C11 p7), el checkpoint del pedido (State, C11 p5),
la memoria confirmada (C10) y el uso del contexto que registra cada decisión (DoD de C10:
poder inspeccionar qué entró al contexto). Los datos de contacto nunca se muestran.
"""

from __future__ import annotations

import json
from typing import Any

from .observability import costo_usd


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
        return f'{p["skill"]} v{p["version"]} ({p["reason"]})'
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
    if nombre in ("skill_body_load", "skill_resource_load"):
        return p.get("resource") or p.get("skill", "")
    if nombre == "run_completed":
        return (f'{p.get("stop_reason")} · {p.get("steps")} pasos · {p.get("input_tokens")}/{p.get("output_tokens")} '
                f'tokens · USD {p.get("costo_usd")}')
    resto = {k: v for k, v in p.items() if k not in ("thread_id", "args_hash")}
    return json.dumps(resto, ensure_ascii=False)[:160]


def traza_legible(eventos: list[dict]) -> list[dict]:
    """Una fila por evento: hora, evento y un detalle corto."""
    return [{"hora": e.get("timestamp", "")[11:19], "evento": e["event"], "detalle": _detalle(e)} for e in eventos]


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
