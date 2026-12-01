"""Fachada del agente: arma las dependencias y expone operaciones simples para la interfaz.

- `pedir(objetivo)`: arranca un pedido nuevo (un `run_id` = un `thread_id` de LangGraph).
- `responder(run_id, decision)`: reanuda un pedido pausado con la decisión del usuario.
- `adaptar_cv(vacante_id)`: pedido explícito del usuario (no se repregunta la intención).
- `pendientes()`: pedidos esperando una decisión (se recuperan aunque se haya cerrado la app).

Progreso en vivo: `pedir`, `adaptar_cv` y `responder` aceptan `al_progresar`. Si se pasa, el
grafo corre con `graph.stream(stream_mode=["custom", "updates"])` y cada evento llega a esa función mientras el agente trabaja; la respuesta
final es la misma que con `invoke`.

Cada pedido tiene su propio thread: así varias propuestas pueden quedar pendientes a la vez
y decidirse en cualquier orden, sin que un pedido nuevo pise a uno en pausa.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import sqlite3
from typing import Any, Callable
import uuid

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.types import Command

from ..config import ScoutSettings
from ..context import compact_conversation
from ..llm import LLMProvider, build_provider
from ..memory import CandidateMemory
from ..observability import JsonlTraceStore
from ..security import delimitar
from ..skills_loader import SkillLoader
from ..sources import HimalayasSource, JobSource, crear_fuentes
from ..sources.detalle import DetalleFetcher, FixtureDetalleFetcher, HttpDetalleFetcher
from ..tools import ToolPolicy, ToolRegistry
from ..tools.adaptar_cv import crear_adaptar_cv
from ..tools.guardar_cv import crear_guardar_cv
from ..tools.analizar_vacante import crear_analizar_vacante
from ..tools.buscar_vacantes import crear_buscar_vacantes
from ..tools.evaluar_fit import crear_evaluar_fit
from ..tools.proponer_adaptar_cv import crear_proponer_adaptar_cv
from ..memory.vacancy_repo import VacancyRepo
from .deciders import Decider, GeminiDecider, OfflineDecider
from .graph import AgentDeps, build_graph

SKILLS_DIR = Path(__file__).resolve().parents[3] / "skills"


@dataclass
class RespuestaAgente:
    """Lo que la interfaz necesita saber después de cada invocación."""

    run_id: str
    estado: str  # "esperando_decision" | "terminado"
    respuesta: str | None = None
    pendiente: dict | None = None
    stop_reason: str | None = None


class ScoutAgent:
    """Punto de entrada del agente para un usuario."""

    def __init__(
        self,
        settings: ScoutSettings,
        user_id: str,
        *,
        provider: LLMProvider | None = None,
        decider: Decider | None = None,
        sources: list[JobSource] | None = None,
        fetcher: DetalleFetcher | None = None,
        checkpointer=None,
        skills_dir: str | Path = SKILLS_DIR,
    ):
        """Arma memoria, repo, tools, policy, decider y grafo.

        Los parámetros opcionales permiten inyectar fakes en tests; por defecto se eligen
        según la configuración (Gemini real u offline).
        """
        self.settings = settings
        self.user_id = user_id
        settings.scout_data_dir.mkdir(parents=True, exist_ok=True)

        self.memory = CandidateMemory(settings.memory_db_path, user_id)
        self.repo = VacancyRepo(settings.vacancy_db_path)
        self.traces = JsonlTraceStore(settings.trace_path)
        self.provider = provider or build_provider(settings)
        # Routing de modelo: el CV puede usar otro modelo. Un provider inyectado (tests) se usa para todo.
        self.cv_provider = provider or (
            self.provider if settings.modelo_cv == settings.default_model
            else build_provider(settings, model=settings.modelo_cv)
        )
        prefs = self.memory.cargar_preferencias()
        self.sources = sources if sources is not None else crear_fuentes(
            settings, pais_residencia=prefs.pais_residencia if prefs else None
        )
        self.fetcher = fetcher or (FixtureDetalleFetcher() if settings.scout_offline else HttpDetalleFetcher())
        skills = self.skills = SkillLoader(skills_dir)

        llm_args = {
            "timeout_seconds": settings.request_timeout_seconds,
            "max_retries": settings.max_retries,
            "retry_base_delay_seconds": settings.retry_base_delay_seconds,
        }
        self.registry = ToolRegistry()
        self.registry.register(crear_buscar_vacantes(
            user_id=user_id, sources=self.sources, repo=self.repo,
            cargar_perfil=self.memory.cargar_perfil, cargar_preferencias=self.memory.cargar_preferencias,
        ))
        self.registry.register(crear_evaluar_fit(
            user_id=user_id, repo=self.repo, provider=self.provider, skills=skills,
            cargar_perfil=self.memory.cargar_perfil, cargar_preferencias=self.memory.cargar_preferencias,
            max_concurrency=settings.max_concurrency, **llm_args,
        ))
        self.registry.register(crear_analizar_vacante(
            user_id=user_id, repo=self.repo, provider=self.provider, fetcher=self.fetcher,
            **llm_args,
        ))
        self.registry.register(crear_proponer_adaptar_cv(
            user_id=user_id, repo=self.repo, cargar_preferencias=self.memory.cargar_preferencias,
            cargar_perfil=self.memory.cargar_perfil,
        ))
        self.registry.register(crear_guardar_cv(user_id=user_id, repo=self.repo))
        self.registry.register(crear_adaptar_cv(
            user_id=user_id, repo=self.repo, provider=self.cv_provider, skills=skills,
            cargar_perfil=self.memory.cargar_perfil, max_vueltas=settings.scout_max_vueltas_revisor, **llm_args,
        ))

        if decider is None:
            decider = (
                # El decider es el paso más frecuente: ante un 503 ("high demand") vale esperar un poco más.
                GeminiDecider(settings.api_key_value(), settings.default_model,
                              max_retries=max(3, settings.max_retries), base_delay_s=1.0,
                              http_timeout_s=settings.gemini_http_timeout_seconds)
                if settings.use_real_gemini
                else OfflineDecider()
            )

        self._conn = None
        if checkpointer is None:
            # WAL + timeout: la API y la app de Streamlit pueden abrir el mismo checkpointer.
            self._conn = sqlite3.connect(settings.checkpoint_db_path, check_same_thread=False, timeout=10)
            self._conn.execute("PRAGMA journal_mode=WAL")
            checkpointer = SqliteSaver(self._conn)
        self.graph = build_graph(
            AgentDeps(
                user_id=user_id,
                registry=self.registry,
                policy=ToolPolicy(),
                repo=self.repo,
                memory=self.memory,
                decider=decider,
                traces=self.traces,
                skills=skills,
                input_usd_per_million=settings.input_usd_per_million,
                output_usd_per_million=settings.output_usd_per_million,
                max_costo_usd=settings.scout_max_costo_usd_por_run,
                fetcher=self.fetcher,
                max_steps=settings.scout_max_steps,
                max_tool_calls=settings.scout_max_tool_calls,
                max_analisis_profundos=settings.scout_max_analisis_profundos,
                timeout_s=settings.scout_run_timeout_seconds,
            ),
            checkpointer,
        )

    # -- operaciones -------------------------------------------------------

    def _config(self, run_id: str) -> dict:
        """Config de LangGraph para un pedido: el checkpointer se direcciona por `thread_id`."""
        thread_id = self.repo.thread_de(run_id)
        if thread_id is None:
            raise ValueError(f"Pedido desconocido: {run_id}")
        return {"configurable": {"thread_id": thread_id}, "recursion_limit": 200}

    def _texto_pendientes(self, ids: list[str], tope: int = 20) -> str:
        """Las vacantes por evaluar, como dato para el contexto del agente (títulos externos: delimitados)."""
        lineas = []
        for vid in ids[:tope]:
            vacante = self.repo.obtener_vacante(vid)
            if vacante is not None:
                lineas.append(f"- {vid}: {vacante.titulo} · {vacante.empresa}")
        return delimitar("vacantes_por_evaluar", "\n".join(lineas)) if lineas else ""

    def _nuevo_run(self, objetivo: str, conversacion_id: str | None) -> tuple[str, str]:
        run_id, thread_id = "run-" + uuid.uuid4().hex[:12], "thr-" + uuid.uuid4().hex[:12]
        self.repo.registrar_run(self.user_id, run_id, objetivo, thread_id=thread_id, conv_id=conversacion_id)
        return run_id, thread_id

    def _actualizar_pais(self) -> None:
        """Himalayas filtra por país: se usa el país vigente de las preferencias."""
        prefs = self.memory.cargar_preferencias()
        for source in self.sources:
            if isinstance(source, HimalayasSource):
                source.pais = prefs.pais_residencia if prefs else None

    def _correr(self, entrada: Any, config: dict, al_progresar: Callable[[dict], None] | None) -> dict:
        """Corre el grafo. Con `al_progresar`, en modo stream: avisa cada paso mientras trabaja.

        Cada evento trae su `tipo` (ver `progreso.py`): `progreso` (aviso legible), `nodo`
        (corriendo / hecho / esperando / error), `skill`, `modelo` y `tool`. Los emiten los nodos
        del grafo mientras trabajan (`stream_mode="custom"`).
        """
        if al_progresar is None:
            return self.graph.invoke(entrada, config)
        for dato in self.graph.stream(entrada, config, stream_mode="custom"):
            al_progresar(dato)
        # La salida equivalente a `invoke`: el state final y, si quedó en pausa, la interrupción.
        snapshot = self.graph.get_state(config)
        salida = dict(snapshot.values)
        interrupciones = [i for task in snapshot.tasks for i in task.interrupts]
        if interrupciones:
            salida["__interrupt__"] = interrupciones
        return salida

    def _respuesta(self, run_id: str, output: dict) -> RespuestaAgente:
        interrupciones = output.get("__interrupt__")
        if interrupciones:
            return RespuestaAgente(run_id=run_id, estado="esperando_decision", pendiente=interrupciones[0].value)
        if output.get("answer"):
            # La respuesta va a la conversación donde nació el pedido.
            self.repo.guardar_mensaje(self.user_id, "assistant", output["answer"], run_id=run_id,
                                      conv_id=self.repo.conversacion_de_run(run_id))
        return RespuestaAgente(
            run_id=run_id, estado="terminado", respuesta=output.get("answer"), stop_reason=output.get("stop_reason")
        )

    def sin_evaluar(self, ids: list[str]) -> list[str]:
        """De esos ids, los que todavía no tienen evaluación (o la última falló), en el mismo orden."""
        def pendiente(vid: str) -> bool:
            previa = self.repo.ultima_evaluacion(self.user_id, vid)
            return previa is None or previa.status == "ERROR"
        return [vid for vid in ids if pendiente(vid)]

    def pendientes_de_la_conversacion(self, conversacion_id: str | None) -> list[str]:
        """Vacantes de la última búsqueda de la conversación que quedaron por evaluar.

        Salen del último mensaje de vacantes del chat (que guarda cuáles quedaron afuera del lote
        de 10) y se descuentan las que ya se evaluaron después. Así "evaluá las que faltan"
        evalúa exactamente esas, sin volver a buscar.
        """
        for mensaje in reversed(self.repo.historial(self.user_id, conv_id=conversacion_id, limite=200)):
            datos = mensaje.get("datos") or {}
            if mensaje.get("tipo") == "vacantes" and "pendientes" in datos:
                return self.sin_evaluar(list(datos["pendientes"]))
        return []

    def historial(self, *, conversacion_id: str | None = None, limite: int = 50) -> list[dict]:
        """Historial del chat guardado (de una conversación, si se indica)."""
        return self.repo.historial(self.user_id, conv_id=conversacion_id, limite=limite)

    def pedir(
        self, objetivo: str, *, historial: list[dict] | None = None, conversacion_id: str | None = None,
        al_progresar: Callable[[dict], None] | None = None,
    ) -> RespuestaAgente:
        """Arranca un pedido nuevo del usuario.

        Args:
            objetivo: Mensaje del usuario.
            historial: Mensajes previos del chat (`role`, `content`). Si no se pasa, se usa
                el historial guardado. Se compacta antes de pasarlo al agente:
                resumen de lo viejo + ventana reciente intacta.
            conversacion_id: Conversación (sesión) del pedido. El agente ve solo el chat de esa
                conversación; perfil, preferencias y vacantes evaluadas son del usuario.
            al_progresar: Si se pasa, recibe el progreso en vivo (ver `_correr`).
        """
        self._actualizar_pais()
        if historial is None:
            # Solo conversación legible: las marcas internas de la UI no tienen texto.
            historial = [m for m in self.repo.historial(self.user_id, conv_id=conversacion_id) if m["content"]]
        run_id, thread_id = self._nuevo_run(objetivo, conversacion_id)
        self.repo.guardar_mensaje(self.user_id, "user", objetivo, run_id=run_id, conv_id=conversacion_id)
        compacto = compact_conversation(historial, keep_last=6)
        pendientes = self.pendientes_de_la_conversacion(conversacion_id)
        conversacion = {
            "resumen": compacto["summary"],
            "reciente": "\n".join(f"- {m.get('role')}: {m.get('content')}" for m in compacto["recent"]),
            "pendientes": self._texto_pendientes(pendientes),
            # La lista exacta: si el agente evalúa "las que faltan", el código completa los ids.
            "pendientes_ids": pendientes,
            # Propuestas de esta conversación que esperan tu decisión: se propone de a una, salvo una mejor.
            "propuestas_abiertas": self.propuestas_abiertas(conversacion_id),
        }
        output = self._correr(
            {"run_id": run_id, "thread_id": thread_id, "conversacion_id": conversacion_id, "objetivo": objetivo,
             "conversacion": conversacion, "pedido_explicito": None},
            self._config(run_id), al_progresar,
        )
        return self._respuesta(run_id, output)

    def adaptar_cv(self, vacante_id: str, *, conversacion_id: str | None = None,
                   al_progresar: Callable[[dict], None] | None = None) -> RespuestaAgente:
        """Pedido explícito del usuario (botón "Adaptar CV"): no se repregunta la intención."""
        objetivo = f"Adaptar el CV para la vacante {vacante_id}"
        run_id, thread_id = self._nuevo_run(objetivo, conversacion_id)
        output = self._correr(
            {"run_id": run_id, "thread_id": thread_id, "conversacion_id": conversacion_id, "objetivo": objetivo,
             "pedido_explicito": vacante_id},
            self._config(run_id), al_progresar,
        )
        return self._respuesta(run_id, output)

    def responder(self, run_id: str, decision: dict, *,
                  al_progresar: Callable[[dict], None] | None = None) -> RespuestaAgente:
        """Reanuda un pedido pausado con la decisión del usuario (aprobar, editar o rechazar)."""
        output = self._correr(Command(resume=decision), self._config(run_id), al_progresar)
        return self._respuesta(run_id, output)

    def reanudar(self, run_id: str) -> RespuestaAgente:
        """Retoma un pedido que se cortó por una caída, desde su último checkpoint.

        Si se había empezado un efecto (generar o guardar el CV), el registro de acciones
        evita repetirlo: primero se busca el resultado que dejó.
        """
        output = self.graph.invoke(None, self._config(run_id))
        return self._respuesta(run_id, output)

    def pendiente(self, run_id: str) -> dict | None:
        """Lo que un pedido está esperando, o `None` si no está en pausa."""
        snapshot = self.graph.get_state(self._config(run_id))
        for task in snapshot.tasks:
            if task.interrupts:
                return task.interrupts[0].value
        return None

    def estado(self, run_id: str) -> dict:
        """State del checkpoint de un pedido y los próximos nodos (para inspeccionarlo)."""
        snapshot = self.graph.get_state(self._config(run_id))
        return {"values": dict(snapshot.values), "next": list(snapshot.next)}

    def propuestas_abiertas(self, conversacion_id: str | None) -> list[dict]:
        """Las vacantes con una pausa esperando tu decisión en la conversación, con su encaje."""
        abiertas = []
        for run_id, pendiente in self.pendientes(conversacion_id=conversacion_id):
            vacante_id = ((pendiente.get("accion") or {}).get("args") or {}).get("vacante_id")
            if not vacante_id:
                continue
            evaluacion = self.repo.ultima_evaluacion(self.user_id, vacante_id)
            fit = evaluacion.evaluacion.fit if evaluacion and evaluacion.evaluacion else None
            abiertas.append({"run_id": run_id, "vacante_id": vacante_id, "fit": fit, "tipo": pendiente.get("tipo")})
        return abiertas

    def pendientes(self, *, conversacion_id: str | None = None) -> list[tuple[str, dict]]:
        """Pedidos que esperan una decisión (de una conversación, si se indica)."""
        resultado = []
        for run_id in self.repo.listar_runs(self.user_id, conv_id=conversacion_id):
            valor = self.pendiente(run_id)
            if valor is not None:
                resultado.append((run_id, valor))
        return resultado

    def close(self) -> None:
        """Libera conexiones (checkpointer y fuentes HTTP)."""
        for source in self.sources:
            source.close()
        close = getattr(self.fetcher, "close", None)
        if close:
            close()
        if self._conn is not None:
            self._conn.close()
