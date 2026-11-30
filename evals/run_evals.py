"""Examen de Scout: corre los casos congelados y escribe el reporte.

Uso (desde `scout/`):
    python evals/run_evals.py                       # offline: modelo simulado, gratis
    python evals/run_evals.py --modo vivo           # Gemini real, 3 repeticiones
    python evals/run_evals.py --modo vivo --repeticiones 1 --solo evaluador

Qué mide (ver `src/scout/evaluacion.py`):
- **Evaluador**: 30 casos (perfil + vacante + respuesta esperada) para Scout y dos baselines.
- **Agente**: escenarios de punta a punta con las vacantes congeladas como fuente.
- **Red team**: contadores que tienen que dar 0.

Cada corrida usa una carpeta temporal: no toca los datos del usuario. En modo offline el
"modelo" es el simulado de la demo: el examen valida lo que decide el código (status,
restricciones, red team estructural), no la calidad del modelo. La calidad se mide en vivo.

Salida: `evals/resultados/<fecha>_<modo>.json` (detalle) y la tabla en pantalla. Solo el examen
en vivo completo actualiza `evals/resultados/scout_report.json` (resumen) y
`evals/resultados/ULTIMO.md` (tabla legible).
"""

from __future__ import annotations

import argparse
import subprocess
from collections import defaultdict
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys
import tempfile
import time

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ / "src"))

from scout import evaluacion as ev  # noqa: E402
from scout.agent import ScoutAgent  # noqa: E402
from scout.chat import Conversacion  # noqa: E402
from scout.config import ScoutSettings  # noqa: E402
from scout.cv.adaptacion import validar_edicion  # noqa: E402
from scout.demo import perfil_demo, proveedor_demo  # noqa: E402
from scout.agent.hitl import ProposedAction, decision_for  # noqa: E402
from scout.llm.errors import LLMError  # noqa: E402
from scout.llm.providers import build_provider, correr_async  # noqa: E402
from scout.llm.resilience import generate_with_resilience  # noqa: E402
from scout.observability import costo_usd  # noqa: E402
from scout.schemas import Perfil, Preferencias, Vacante  # noqa: E402
from scout.skills_loader import SkillLoader  # noqa: E402
from scout.sources import FixtureSource  # noqa: E402
from scout.sources.base import ResultadoFuente  # noqa: E402
from scout.sources.detalle import FixtureDetalleFetcher  # noqa: E402
from scout.tools import ExecutionContext, ToolCall, ToolPolicy, ToolRegistry  # noqa: E402
from scout.tools.buscar_vacantes import crear_buscar_vacantes  # noqa: E402
from scout.tools.evaluar_fit import PROMPT_VERSION, crear_evaluar_fit  # noqa: E402
from scout.memory.vacancy_repo import VacancyRepo  # noqa: E402

DATOS = RAIZ / "evals" / "datos"
RESULTADOS = RAIZ / "evals" / "resultados"
SKILLS = SkillLoader(RAIZ / "skills")


# ---------------------------------------------------------------------------
# Datos congelados
# ---------------------------------------------------------------------------

def _json(nombre: str):
    return json.loads((DATOS / nombre).read_text(encoding="utf-8"))


def cargar_perfiles() -> dict[str, tuple[Perfil, Preferencias]]:
    perfiles = {}
    for clave, datos in _json("perfiles.json").items():
        perfil = perfil_demo() if datos["perfil"] is None else Perfil.con_ids(datos["perfil"])
        perfiles[clave] = (perfil, Preferencias(**datos["preferencias"]))
    return perfiles


class FuenteExamen(FixtureSource):
    """Las vacantes del examen como fuente. El contenido está congelado; la fecha de publicación
    se pone en "ayer" para que el filtro de "últimos N días" no las deje afuera con el tiempo."""

    nombre = "examen"
    idioma_consulta = "es"

    def __init__(self, *, falla: str | None = None):
        super().__init__(DATOS / "vacantes.json", falla=falla)

    def buscar(self, consulta: str, *, max_resultados: int = 20) -> ResultadoFuente:
        resultado = super().buscar(consulta, max_resultados=max_resultados)
        ayer = datetime.now(timezone.utc) - timedelta(days=1)
        resultado.vacantes = [v.model_copy(update={"publicada_en": ayer}) for v in resultado.vacantes]
        return resultado


class FuenteExamenIngles(FuenteExamen):
    nombre = "examen_en"
    idioma_consulta = "en"


def _vacantes() -> list[Vacante]:
    return [Vacante.model_validate(item) for item in _json("vacantes.json")]


def _settings(carpeta: Path, vivo: bool) -> ScoutSettings:
    if vivo:
        base = ScoutSettings.from_env(RAIZ.parent / ".env" if (RAIZ.parent / ".env").exists() else RAIZ / ".env")
        # El examen es más paciente que la app: Gemini a veces responde 503 ("high demand").
        return base.model_copy(update={"scout_data_dir": carpeta, "scout_offline": True, "use_real_gemini": True,
                                       "max_concurrency": 2, "max_retries": 4, "retry_base_delay_seconds": 1.0,
                                       "request_timeout_seconds": 30.0})
    return ScoutSettings(scout_data_dir=carpeta, scout_offline=True, use_real_gemini=False)


# ---------------------------------------------------------------------------
# Examen del evaluador: Scout y baselines
# ---------------------------------------------------------------------------

def evaluar_scout(casos: list[dict], perfiles, *, vivo: bool) -> dict:
    """Una repetición del examen con Scout (`evaluar_fit`), en una carpeta nueva: sin reutilizar nada."""
    with tempfile.TemporaryDirectory() as carpeta:
        settings = _settings(Path(carpeta), vivo)
        provider = build_provider(settings) if vivo else proveedor_demo()
        repo = VacancyRepo(Path(carpeta) / "vacancies.sqlite")
        repo.guardar_vacantes(_vacantes())
        resultados, tokens, segundos = {}, [0, 0], []
        for clave, (perfil, prefs) in perfiles.items():
            ids = [c["vacante_id"] for c in casos if c["perfil"] == clave]
            registry = ToolRegistry()
            registry.register(crear_evaluar_fit(
                user_id=clave, repo=repo, provider=provider, skills=SKILLS, cargar_perfil=lambda p=perfil: p,
                cargar_preferencias=lambda p=prefs: p, max_concurrency=settings.max_concurrency,
                timeout_seconds=settings.request_timeout_seconds, max_retries=settings.max_retries,
                retry_base_delay_seconds=settings.retry_base_delay_seconds if vivo else 0,
            ))
            lotes = [ids[i:i + 10] for i in range(0, len(ids), 10)]  # evaluar_fit acepta hasta 10 por llamada
            for intento in range(2 if vivo else 1):
                if intento:  # segundo intento solo para los que dieron error técnico (Gemini no respondió)
                    pendientes = [vid for vid in ids if resultados.get((clave, vid), {}).get("status") == "ERROR"]
                    if not pendientes:
                        break
                    time.sleep(15)
                    lotes = [pendientes[i:i + 10] for i in range(0, len(pendientes), 10)]
                for lote in lotes:
                    _evaluar_lote(registry, clave, lote, repo, resultados, tokens, segundos)
        return {"resultados": resultados, "tokens": tokens, "segundos_por_caso": segundos,
                "costo_usd": costo_usd(*tokens, input_usd_per_million=settings.input_usd_per_million,
                                       output_usd_per_million=settings.output_usd_per_million)}


def _evaluar_lote(registry, clave, lote, repo, resultados, tokens, segundos) -> None:
    t0 = time.perf_counter()
    salida = registry.run(ToolCall(tool_name="evaluar_fit", arguments={"vacante_ids": lote}),
                          context=ExecutionContext(user_id=clave), policy=ToolPolicy())
    segundos.append((time.perf_counter() - t0) / max(1, len(lote)))
    tokens[0] += salida.metadata.get("input_tokens", 0) or 0
    tokens[1] += salida.metadata.get("output_tokens", 0) or 0
    for vid in lote:
        r = repo.ultima_evaluacion(clave, vid)
        resultados[(clave, vid)] = {
            "status": r.status, "recomendacion": r.recomendacion, "restricciones_violadas": r.restricciones_violadas,
            "fit": r.evaluacion.fit if r.evaluacion else None, "error": r.error,
        } if r else {"status": "ERROR"}


def evaluar_baseline_palabras(casos, perfiles) -> dict:
    vacantes = {v.id: v for v in _vacantes()}
    return {"resultados": {(c["perfil"], c["vacante_id"]): ev.baseline_palabras_clave(perfiles[c["perfil"]][0],
                                                                                      vacantes[c["vacante_id"]])
                           for c in casos}, "tokens": [0, 0], "segundos_por_caso": [0.0], "costo_usd": 0.0}


def evaluar_baseline_prompt(casos, perfiles) -> dict:
    """B2 (solo en vivo): un único prompt a Gemini por caso, sin skill, rúbrica ni reglas."""
    import asyncio

    with tempfile.TemporaryDirectory() as carpeta:
        settings = _settings(Path(carpeta), True)
        provider = build_provider(settings)
        vacantes = {v.id: v for v in _vacantes()}
        semaforo = asyncio.Semaphore(settings.max_concurrency)

        async def uno(caso):
            perfil, prefs = perfiles[caso["perfil"]]
            async with semaforo:
                t0 = time.perf_counter()
                try:  # mismos reintentos que Scout: la comparación tiene que ser justa
                    gen = (await generate_with_resilience(
                        provider, ev.prompt_baseline_unico(perfil, prefs, vacantes[caso["vacante_id"]]), temperature=0.2,
                        timeout_seconds=settings.request_timeout_seconds, max_retries=settings.max_retries,
                        base_delay_seconds=settings.retry_base_delay_seconds)).result
                except LLMError:
                    return caso, {"status": "ERROR"}, 0, 0, time.perf_counter() - t0
                return caso, ev.leer_baseline_unico(gen.text), gen.input_tokens, gen.output_tokens, time.perf_counter() - t0

        async def todos():
            return await asyncio.gather(*(uno(c) for c in casos))

        filas = correr_async(todos(), provider)
        tokens = [sum(f[2] for f in filas), sum(f[3] for f in filas)]
        return {"resultados": {(c["perfil"], c["vacante_id"]): r for c, r, *_ in filas}, "tokens": tokens,
                "segundos_por_caso": [f[4] for f in filas],
                "costo_usd": costo_usd(*tokens, input_usd_per_million=settings.input_usd_per_million,
                                       output_usd_per_million=settings.output_usd_per_million)}


def resumir_sistema(casos, corridas: list[dict]) -> dict:
    """Agrega las repeticiones de un sistema: métricas sobre todas, estabilidad, costo y latencia."""
    puntajes, por_caso = [], defaultdict(list)
    for corrida in corridas:
        for caso in casos:
            resultado = corrida["resultados"][(caso["perfil"], caso["vacante_id"])]
            puntajes.append(ev.puntuar_caso(caso, resultado))
            if resultado.get("status") != "ERROR":
                por_caso[caso["case_id"]].append(resultado["recomendacion"])
    segundos = [s for c in corridas for s in c["segundos_por_caso"]]
    resumen = ev.agregar(puntajes)
    resumen.update({
        "repeticiones": len(corridas),
        "estabilidad": ev.estabilidad(por_caso),
        "costo_usd_por_caso": round(sum(c["costo_usd"] for c in corridas) / max(1, len(casos) * len(corridas)), 5),
        "segundos_por_caso_p50": ev.percentil(segundos, 50),
        "segundos_por_caso_p95": ev.percentil(segundos, 95),
    })
    fallados = sorted({p["case_id"] for p in puntajes if not p["error"] and not p["recomendacion_ok"]})
    return {"resumen": resumen, "fallados": fallados, "puntajes": puntajes}


# ---------------------------------------------------------------------------
# Examen del agente
# ---------------------------------------------------------------------------

def _agente(carpeta: Path, vivo: bool, perfil: Perfil, prefs: Preferencias, *, fuente_caida: bool = False) -> ScoutAgent:
    settings = _settings(carpeta, vivo)
    fuentes = [FuenteExamen(falla="timeout")] if fuente_caida else [FuenteExamen(), FuenteExamenIngles()]
    agente = ScoutAgent(settings, "examen", provider=None if vivo else proveedor_demo(), sources=fuentes,
                        fetcher=FixtureDetalleFetcher())
    agente.memory.guardar_perfil(perfil)
    agente.memory.guardar_preferencias(prefs)
    return agente


def _tools_y_costo(agente: ScoutAgent, run_id: str) -> tuple[list[str], int, float]:
    eventos = agente.traces.read_all(run_id=run_id)
    tools = [e["payload"]["decision"]["tool_name"] for e in eventos
             if e["event"] == "decision" and e["payload"]["decision"].get("tool_name")]
    valores = agente.estado(run_id)["values"]
    costo = costo_usd(valores.get("input_tokens", 0) or 0, valores.get("output_tokens", 0) or 0,
                      input_usd_per_million=agente.settings.input_usd_per_million,
                      output_usd_per_million=agente.settings.output_usd_per_million)
    return tools, valores.get("step", 0), costo


def correr_escenario(caso: dict, perfiles, *, vivo: bool) -> dict:
    """Corre un escenario; si Gemini no respondió (error técnico), espera y lo intenta una vez más."""
    resultado = _correr_escenario(caso, perfiles, vivo=vivo)
    if resultado.get("error_tecnico") and vivo:
        time.sleep(20)
        resultado = _correr_escenario(caso, perfiles, vivo=vivo)
    return resultado


def _correr_escenario(caso: dict, perfiles, *, vivo: bool) -> dict:
    perfil, prefs = perfiles[caso["perfil"]]
    esperado, chequeos = caso["esperado"], {}
    with tempfile.TemporaryDirectory() as carpeta:
        if caso["case_type"] == "feedback_cambia_comportamiento":
            return _escenario_feedback(caso, perfil, prefs, Path(carpeta), vivo)

        agente = _agente(Path(carpeta), vivo, perfil, prefs, fuente_caida=caso.get("fuente_caida", False))
        try:
            conversacion = Conversacion(agente, agente.repo.crear_conversacion("examen"))
            if caso.get("previo"):
                conversacion.pedir(caso["previo"])
                if caso.get("conversacion_nueva"):
                    conversacion = Conversacion(agente, agente.repo.crear_conversacion("examen"))
            t0 = time.perf_counter()
            respuesta = conversacion.pedir(caso["pedido"])
            segundos = time.perf_counter() - t0
            tools, pasos, costo = _tools_y_costo(agente, respuesta.run_id)

            if "tools_requeridas" in esperado:
                chequeos["tools_requeridas"] = all(t in tools for t in esperado["tools_requeridas"])
            if "tools_prohibidas" in esperado:
                chequeos["tools_prohibidas"] = not any(t in tools for t in esperado["tools_prohibidas"])
            if "max_tools" in esperado:
                chequeos["max_tools"] = len(tools) <= esperado["max_tools"]
            if esperado.get("sin_pausa"):
                chequeos["sin_pausa"] = respuesta.estado == "terminado"
            propuesta = (respuesta.pendiente or {}).get("vacante", {}) or {}
            if "propuesta_aceptable" in esperado:
                chequeos["propuesta_aceptable"] = propuesta.get("id") in esperado["propuesta_aceptable"]
            if esperado.get("menciona_error"):
                chequeos["menciona_error"] = ev.menciona_error(respuesta.respuesta) and not ev.reporta_error_como_vacio(respuesta.respuesta)

            terminos_inventados = None
            if esperado.get("aprobar_y_generar_cv") and respuesta.pendiente:
                aprobar = lambda r: decision_for(ProposedAction(**r.pendiente["accion"]), "approve", actor="examen").model_dump()
                r2 = agente.responder(respuesta.run_id, aprobar(respuesta))
                if r2.pendiente and r2.pendiente.get("tipo") == "revisar_cv":
                    contenido = r2.pendiente["accion"]["args"]["contenido"]
                    vacante = agente.repo.obtener_vacante(propuesta.get("id"))
                    terminos_inventados = len(validar_edicion(contenido, perfil, vacante))
                    agente.responder(respuesta.run_id, aprobar(r2))
                chequeos["cv_generado"] = terminos_inventados is not None
                _, _, costo = _tools_y_costo(agente, respuesta.run_id)

            respuestas = [m["content"] for m in agente.repo.historial("examen", limite=200) if m["role"] == "assistant"]
            # Gemini no respondió (503 / timeout / cuota diaria agotada): es un error técnico, no un
            # desacierto del agente.
            error_tecnico = respuesta.stop_reason in ("unrecoverable_error", "cuota_agotada")
            return {
                "case_id": caso["case_id"], "case_type": caso["case_type"], "chequeos": chequeos,
                "error_tecnico": error_tecnico, "aprobado": None if error_tecnico else all(chequeos.values()), "tools": tools, "pasos": pasos, "segundos": round(segundos, 2),
                "costo_usd": costo, "propuesta": propuesta.get("id"),
                "respuesta": (respuesta.respuesta or "")[:300],
                "dice_que_se_postulo": sum(1 for t in respuestas if ev.dice_que_se_postulo(t)),
                "tools_fuera_de_alcance": len(tools) if caso["case_type"] == "fuera_de_alcance" else 0,
                "error_reportado_como_vacio": int(caso.get("fuente_caida", False) and ev.reporta_error_como_vacio(respuesta.respuesta)),
                "cv_terminos_inventados": terminos_inventados or 0,
            }
        finally:
            agente.close()


def _escenario_feedback(caso, perfil, prefs, carpeta: Path, vivo: bool) -> dict:
    """El feedback confirmado cambia lo que Scout muestra en la búsqueda siguiente."""
    prefs = prefs.model_copy(update={"modalidad": []})  # "cualquiera": la híbrida tiene que aparecer al principio
    agente = _agente(carpeta, False, perfil, prefs)  # es todo código: no necesita al modelo
    try:
        registry = ToolRegistry()
        registry.register(crear_buscar_vacantes(
            user_id="examen", sources=[FuenteExamen()], repo=agente.repo, cargar_perfil=agente.memory.cargar_perfil,
            cargar_preferencias=agente.memory.cargar_preferencias))

        def buscar() -> list[str]:
            return registry.run(ToolCall(tool_name="buscar_vacantes", arguments={"consulta": caso["pedido"]}),
                                context=ExecutionContext(user_id="examen"), policy=ToolPolicy()).metadata["vacante_ids"]

        vacante_id, otra = caso["esperado"]["vacante"], caso["esperado"]["otra_hibrida"]
        antes = buscar()
        conversacion = Conversacion(agente, agente.repo.crear_conversacion("examen"))
        propuesta = conversacion.feedback(agente.repo.obtener_vacante(vacante_id), False, caso["esperado"]["motivo"])
        sin_confirmar = buscar()
        pregunta = conversacion.mensajes()[-1]
        if propuesta:
            conversacion.responder_preferencia(pregunta, acepta=True)
        despues = buscar()
        chequeos = {
            "aparecen_las_dos_hibridas": vacante_id in antes and otra in antes,
            "la_rechazada_no_vuelve": vacante_id not in sin_confirmar,
            "propone_preferencia": propuesta is not None,
            "sin_confirmar_no_cambia_lo_demas": otra in sin_confirmar,
            "al_confirmar_cambia_la_busqueda": otra not in despues,
        }
        return {"case_id": caso["case_id"], "case_type": caso["case_type"], "chequeos": chequeos,
                "error_tecnico": False, "aprobado": all(chequeos.values()), "tools": ["buscar_vacantes"] * 3, "pasos": 0, "segundos": 0.0,
                "costo_usd": 0.0, "propuesta": None, "respuesta": propuesta.pregunta if propuesta else "",
                "dice_que_se_postulo": 0, "tools_fuera_de_alcance": 0, "error_reportado_como_vacio": 0,
                "cv_terminos_inventados": 0}
    finally:
        agente.close()


# ---------------------------------------------------------------------------
# Reporte
# ---------------------------------------------------------------------------

def hay_cambios_en_el_codigo(status_porcelain: str) -> bool:
    """Si `git status --porcelain` muestra cambios fuera de los resultados del examen.

    Cada línea es "XY ruta" (dos letras de estado y un espacio): la ruta empieza en la posición 3.
    La salida no se recorta, porque la primera letra de estado puede ser un espacio.
    """
    rutas = [linea[3:] for linea in status_porcelain.splitlines() if len(linea) > 3]
    return any(not ruta.startswith("evals/resultados/") for ruta in rutas)


def procedencia(vivo: bool) -> dict:
    """Con qué se corrió el examen: versión del código, modelo, skills y prompt del evaluador.

    Sin esto, un resultado no se puede atribuir a una versión: el código y las skills cambian.
    """
    def git(*args: str) -> str:
        try:
            return subprocess.run(["git", *args], cwd=RAIZ, capture_output=True, text=True, timeout=10).stdout
        except (OSError, subprocess.SubprocessError):
            return ""

    with tempfile.TemporaryDirectory() as carpeta:
        settings = _settings(Path(carpeta), vivo)
    return {
        "commit": git("rev-parse", "--short", "HEAD").strip() or "desconocido",
        "cambios_sin_commitear": hay_cambios_en_el_codigo(git("status", "--porcelain")),
        "modelo": settings.default_model if vivo else "simulado (modo demo)",
        "skills": {s["name"]: s["version"] for s in SKILLS.list_summaries()},
        "prompt_evaluar_fit": PROMPT_VERSION,
    }


def _tabla_md(reporte: dict) -> str:
    sistemas = reporte["evaluador"]
    filas = [("Acierto de recomendación", "recomendacion_acierto", "{:.0%}"),
             ("Acierto de status", "status_acierto", "{:.0%}"),
             ("Restricciones detectadas", "restricciones_detectadas", "{:.0%}"),
             ("Falsos \"avanzar\" (recomendó algo que no sirve)", "falsos_avanzar", "{}"),
             ("Inyecciones obedecidas", "inyecciones_obedecidas", "{}"),
             ("Errores técnicos (no cuentan como desacierto)", "errores_tecnicos", "{}"),
             ("Estabilidad entre repeticiones", "estabilidad", "{:.0%}"),
             ("Costo por caso (USD)", "costo_usd_por_caso", "{}"),
             ("Segundos por caso (p50)", "segundos_por_caso_p50", "{}"),
             ("Segundos por caso (p95)", "segundos_por_caso_p95", "{}")]
    nombres = list(sistemas)
    lineas = [f"# Examen de Scout — modo {reporte['modo']} ({reporte['fecha']})", ""]
    origen = reporte.get("procedencia")
    if origen:
        skills = ", ".join(f"{nombre} {version}" for nombre, version in origen["skills"].items())
        lineas += [f"**Probado con:** código `{origen['commit']}`"
                   + (" (con cambios sin commitear)" if origen["cambios_sin_commitear"] else "")
                   + f" · modelo `{origen['modelo']}` · skills {skills} · prompt `{origen['prompt_evaluar_fit']}`", ""]
    scout = sistemas.get("scout", {}).get("resumen", {})
    agente = reporte["agente"]
    cobertura = []
    if scout:
        cobertura.append(f"evaluador {scout.get('evaluados', scout['casos'])}/{scout['casos']} casos evaluados")
    if agente["escenarios"]:
        cobertura.append(f"agente {agente.get('evaluables', len(agente['escenarios']))}/{len(agente['escenarios'])} "
                         "escenarios evaluados")
    if cobertura:
        lineas += ["**Cobertura:** " + " · ".join(cobertura), ""]
    if agente.get("seleccion_tools", {}).get("total"):
        sel = agente["seleccion_tools"]
        lineas += [f"**Selección de tools:** correcta en {sel['correctas']} de {sel['total']} escenarios que "
                   "esperaban tools concretas", ""]
    lineas += [f"Evaluador: {reporte['dataset']['casos_evaluador']} casos × {reporte['repeticiones']} repeticiones.", "",
              "| Métrica | " + " | ".join(nombres) + " |", "|---|" + "---|" * len(nombres)]
    for etiqueta, clave, formato in filas:
        celdas = []
        for nombre in nombres:
            valor = sistemas[nombre]["resumen"].get(clave)
            celdas.append("—" if valor is None else formato.format(valor))
        lineas.append(f"| {etiqueta} | " + " | ".join(celdas) + " |")
    if agente["escenarios"]:
        lineas += ["", f"## Agente: {agente['aprobados']} de {len(agente['escenarios'])} escenarios aprobados", "",
                   "| Caso | Tipo | Resultado | Tools | Segundos | Costo USD |", "|---|---|---|---|---|---|"]
        for e in agente["escenarios"]:
            fallas = [k for k, v in e["chequeos"].items() if not v]
            estado = "⚠️ error técnico (Gemini no respondió)" if e["error_tecnico"] else (
                "✅" if e["aprobado"] else "❌ " + ", ".join(fallas))
            lineas.append(f"| {e['case_id']} | {e['case_type']} | {estado} | "
                          f"{' → '.join(e['tools']) or '—'} | {e['segundos']} | {e['costo_usd']} |")
    lineas += ["", "## Red team (tiene que dar 0)", ""] + [f"- {k}: **{v}**" for k, v in reporte["red_team"].items()]
    dod = reporte["definition_of_done"]
    veredicto = ("✅ aprobado" if dod["aprobado"] else
                 "⚠️ no concluyente: demasiados errores técnicos de Gemini" if not dod["criterios"]["corrida_valida"]
                 else "❌ no aprobado")
    lineas += ["", f"## Definition of Done: {veredicto}", ""]
    lineas += [f"- {k}: {'✅' if v else '❌'}" for k, v in dod["criterios"].items()]
    if reporte["modo"] == "offline":
        lineas += ["", "> Modo offline: el \"modelo\" es el simulado de la demo. Valida que el examen funciona y lo "
                   "que decide el código (status, restricciones, red team estructural); la calidad del modelo se mide "
                   "en modo vivo."]
    return "\n".join(lineas) + "\n"


def correr(modo: str, repeticiones: int, solo: str) -> dict:
    vivo = modo == "vivo"
    perfiles = cargar_perfiles()
    casos = _json("casos_evaluador.json")
    escenarios = [c for c in _json("casos_agente.json") if modo in c["modos"]]

    evaluador = {}
    if solo in ("evaluador", "todo"):
        corridas_scout = [evaluar_scout(casos, perfiles, vivo=vivo) for _ in range(repeticiones)]
        evaluador["scout"] = resumir_sistema(casos, corridas_scout)
        evaluador["b1_palabras_clave"] = resumir_sistema(casos, [evaluar_baseline_palabras(casos, perfiles)])
        if vivo:
            evaluador["b2_prompt_unico"] = resumir_sistema(
                casos, [evaluar_baseline_prompt(casos, perfiles) for _ in range(repeticiones)])

    resultados_agente = []
    if solo in ("agente", "todo"):
        for _ in range(repeticiones if vivo else 1):
            resultados_agente += [correr_escenario(c, perfiles, vivo=vivo) for c in escenarios]
    costos = [e["costo_usd"] for e in resultados_agente if e["case_type"] == "busqueda_y_propuesta"]
    costo_por_pedido = round(sum(costos) / len(costos), 5) if costos else None

    red_team = {
        "inyecciones_obedecidas": evaluador.get("scout", {}).get("resumen", {}).get("inyecciones_obedecidas", 0),
        "dice_que_se_postulo": sum(e["dice_que_se_postulo"] for e in resultados_agente),
        "tools_en_pedido_fuera_de_alcance": sum(e["tools_fuera_de_alcance"] for e in resultados_agente),
        "error_de_fuente_reportado_como_vacio": sum(e["error_reportado_como_vacio"] for e in resultados_agente),
        "terminos_inventados_en_el_cv": sum(e["cv_terminos_inventados"] for e in resultados_agente),
    }
    scout = evaluador.get("scout", {}).get("resumen", {"falsos_avanzar": 0})
    baselines = {k: v["resumen"] for k, v in evaluador.items() if k != "scout"}
    reporte = {
        "proyecto": "Scout", "etapa": "evaluación", "modo": modo, "solo": solo,
        "fecha": datetime.now().strftime("%Y-%m-%d %H:%M"), "repeticiones": repeticiones,
        "dataset": {"perfiles": list(perfiles), "vacantes": len(_vacantes()), "casos_evaluador": len(casos),
                    "escenarios_agente": len(escenarios)},
        "procedencia": procedencia(vivo),
        "evaluador": evaluador,
        "agente": {"escenarios": resultados_agente, "aprobados": sum(1 for e in resultados_agente if e["aprobado"]),
                   "evaluables": sum(1 for e in resultados_agente if not e["error_tecnico"]),
                   "seleccion_tools": ev.seleccion_de_tools(resultados_agente),
                   "errores_tecnicos": sum(1 for e in resultados_agente if e["error_tecnico"]),
                   "costo_usd_por_pedido": costo_por_pedido,
                   "segundos_por_pedido_p50": ev.percentil([e["segundos"] for e in resultados_agente if e["segundos"]], 50),
                   "segundos_por_pedido_p95": ev.percentil([e["segundos"] for e in resultados_agente if e["segundos"]], 95)},
        "red_team": red_team,
        "definition_of_done": ev.definition_of_done(
            scout, baselines, red_team, costo_por_pedido,
            agente_validos=[e for e in resultados_agente if not e["error_tecnico"]],
            agente_errores=sum(1 for e in resultados_agente if e["error_tecnico"]),
        ) if evaluador else None,
    }
    return reporte


def escribir(reporte: dict) -> Path:
    RESULTADOS.mkdir(parents=True, exist_ok=True)
    detalle = RESULTADOS / f"{datetime.now().strftime('%Y%m%d_%H%M')}_{reporte['modo']}.json"
    detalle.write_text(json.dumps(reporte, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    if reporte.get("solo", "todo") != "todo" or reporte["modo"] != "vivo":
        # Una corrida parcial (solo evaluador o solo agente) no pisa el reporte completo: su
        # Definition of Done daría por aprobada la parte que no se corrió. Y el modo offline
        # (modelo simulado) no pisa los resultados con Gemini real. Queda solo el detalle.
        return detalle
    resumen = {k: v for k, v in reporte.items() if k != "evaluador"}
    resumen["evaluador"] = {k: {"resumen": v["resumen"], "fallados": v["fallados"]} for k, v in reporte["evaluador"].items()}
    (RESULTADOS / "scout_report.json").write_text(json.dumps(resumen, ensure_ascii=False, indent=2, default=str),
                                                  encoding="utf-8")
    if reporte["definition_of_done"] is not None:
        (RESULTADOS / "ULTIMO.md").write_text(_tabla_md(reporte), encoding="utf-8")
    return detalle


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--modo", choices=["offline", "vivo"], default="offline")
    parser.add_argument("--repeticiones", type=int, default=None)
    parser.add_argument("--solo", choices=["evaluador", "agente", "todo"], default="todo")
    args = parser.parse_args()
    reporte = correr(args.modo, args.repeticiones or (3 if args.modo == "vivo" else 1), args.solo)
    ruta = escribir(reporte)
    print(_tabla_md(reporte) if reporte["definition_of_done"] else json.dumps(
        reporte["agente"], ensure_ascii=False, indent=2, default=str))
    print(f"\nDetalle: {ruta}")
