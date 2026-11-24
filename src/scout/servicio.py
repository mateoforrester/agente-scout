"""Servicio de aplicación de Scout: las operaciones del caso de uso, para cualquier cliente (C14).

Es el **servicio adaptador** de la Clase 14 (`CourseApplication` de `class14_service.py`): ofrece
lo que una persona hace con Scout —conversar, cargar el CV, pedir, decidir, dar feedback, bajar
el CV, inspeccionar— y **no implementa HTTP** (eso es `api.py`) ni inventa otra máquina de estados:

- el agente (`ScoutAgent`) y su grafo de LangGraph deciden y ejecutan (C9-C11);
- `Conversacion` deja todo como mensajes del chat;
- las transiciones de aprobación son las de `hitl.py` (C11): acá solo se rechaza antes una
  decisión que ya se sabe obsoleta, para responder 409 (C14 p20).

La interfaz (Streamlit) no importa nada de esto: llama a la API, que llama a este servicio
(C14 p5, p24). Se prueba sin levantar ningún servidor (C14, "Comprobación 2").
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
import threading
from typing import Any, Callable

from pydantic import ValidationError

from . import inspeccion
from .app_factory import AgenteArmado, crear_agente
from .chat import Conversacion
from .config import ScoutSettings
from .demo import perfil_demo
from .agent.graph import NODOS_INFO
from .exportar import cv_a_pdf
from .hitl import DecisionMismatchError, HumanDecision, ProposedAction
from .schemas import Perfil, Preferencias
from .vacante_manual import VacanteManualError

VERSION = "1.1"
log = logging.getLogger("scout.servicio")

# Campos que un usuario puede editar en cada pausa (los mismos que acepta el grafo).
CAMPOS_EDITABLES = {"aprobar_intencion": set(), "revisar_cv": {"contenido"}}
# Por qué terminó un pedido sin éxito (estado "fallido").
_STOP_FALLIDO = {"unrecoverable_error", "cuota_agotada"}
# El actor que usa la interfaz de Scout; cualquier otro (Swagger, otro programa) queda marcado en el chat.
ACTOR_INTERFAZ = "usuario"
MAX_CV_BYTES = 10 * 1024 * 1024
EXTENSIONES_CV = {".pdf", ".docx"}


class TransicionInvalidaError(ValueError):
    """La operación no corresponde al estado (p. ej. decidir algo que no espera decisión)."""


class EntradaInvalidaError(ValueError):
    """El pedido está bien formado pero no se puede aplicar (p. ej. editar un campo no editable)."""


class ArchivoGrandeError(ValueError):
    """El archivo supera el máximo permitido."""


# Operaciones fuera del agente que usan el modelo: las que muestra la pestaña Pedidos y suman costo.
_OPERACIONES_CON_MODELO = {"cv", "vacante"}
# Cómo terminó cada operación fuera del agente, como lo lee la pestaña Pedidos.
_RESULTADO_OPERACION = {"ok": "listo", "error": "Gemini no respondió", "ilegible": "archivo sin texto",
                        "error_evaluacion": "no se pudo evaluar"}


class ModeloNoDisponibleError(RuntimeError):
    """Gemini no respondió (cuota agotada, saturado o falla). El chat ya tiene el mensaje que lo explica."""


class NoListoError(RuntimeError):
    """El servicio no puede atender todavía (readiness, C14 p29)."""


def _sin_contacto(mensaje: dict) -> dict:
    """Los mensajes del formulario del perfil llevan el perfil completo: el contacto se oculta."""
    datos = mensaje.get("datos") or {}
    if mensaje.get("tipo") == "perfil_borrador" and isinstance(datos.get("perfil"), dict):
        perfil = dict(datos["perfil"])
        if perfil.get("contacto"):
            perfil["contacto"] = "[oculto]"
        mensaje = {**mensaje, "datos": {**datos, "perfil": perfil}}
    return mensaje


class ScoutService:
    """Fachada común que usan la API, los tests y los scripts.

    Args:
        settings: Configuración; por defecto se lee del `.env`.
        armado: Agente ya armado (tests); si no se pasa, se crea con `crear_agente`.
    """

    def __init__(self, settings: ScoutSettings | None = None, *, armado: AgenteArmado | None = None):
        self.armado = armado or crear_agente(settings)
        self.agente = self.armado.agente
        self.user_id = self.agente.user_id
        self.repo = self.agente.repo
        # Un solo worker: SQLite + un lock por proceso (C14 p17: persistir no es concurrencia ilimitada).
        self.lock = threading.RLock()
        # Datos de versiones anteriores sin conversación: se migran una vez, no en un GET (C14 p12).
        self.repo.migrar_sin_conversacion(self.user_id)

    def close(self, *, espera_s: float = 30.0) -> None:
        """Cierra las conexiones; antes espera a que termine el pedido en curso (si hay)."""
        tomado = self.lock.acquire(timeout=espera_s)
        if not tomado:
            log.warning("Cierre con un pedido en curso: queda retomable desde su checkpoint")
        try:
            self.agente.close()
        finally:
            if tomado:
                self.lock.release()

    # -- salud -------------------------------------------------------------

    def listo(self) -> dict:
        """Readiness: verifica contratos, no solo que existan archivos (C14 celda 5, C13 celda 3)."""
        problemas = []
        carpeta = self.agente.settings.scout_data_dir
        if not os.access(carpeta, os.W_OK):
            problemas.append(f"no se puede escribir en {carpeta}")
        try:
            skills = {s["name"]: s["version"] for s in self.agente.skills.list_summaries()}
        except (OSError, ValueError) as exc:
            skills = {}
            problemas.append(f"skills ilegibles: {exc}")
        for requerida in ("busqueda-laboral", "adaptacion-cv"):
            if requerida not in skills:
                problemas.append(f"falta la skill {requerida}")
        try:
            self.repo.listar_conversaciones(self.user_id)
            self.agente.memory.cargar_preferencias()
        except Exception as exc:  # noqa: BLE001 - cualquier falla de la base es "no listo"
            problemas.append(f"base de datos: {type(exc).__name__}")
        if self.armado.modo_vivo and not self.agente.settings.api_key_value():
            problemas.append("falta GEMINI_API_KEY")
        if problemas:
            raise NoListoError("; ".join(problemas))
        # `servicio` y `version` le permiten a la interfaz confirmar que habla con Scout (y no con
        # otra API que esté en el mismo puerto) y con una versión compatible.
        return {"status": "ready", "servicio": "scout", "version": VERSION, "modo": self.armado.modo,
                "skills": skills}

    def arquitectura(self) -> dict:
        """Qué hay adentro, leído del código que corre (como `/api/architecture` de `agente_c13`)."""
        grafo = self.agente.graph.get_graph()
        nodos = [n for n in grafo.nodes if not n.startswith("__")]
        return {
            "modo": self.armado.modo,
            "nodos": nodos,
            # Con `condicional` y sin las vueltas de un nodo a sí mismo (reintentos de la pausa).
            "aristas": [{"origen": e.source, "destino": e.target, "condicional": bool(e.conditional)}
                        for e in grafo.edges if e.source != e.target],
            "nodos_info": {n: NODOS_INFO.get(n, {}) for n in nodos},
            "tools": {nombre: tool.kind for nombre, tool in self.agente.registry.tools.items()},
            "skills": [{"nombre": s["name"], "version": s["version"], "tools": s["tool_hints"]}
                       for s in self.agente.skills.list_summaries()],
            "hitl": ["aprobar_intencion", "revisar_cv"],
            "checkpointer": type(self.agente.graph.checkpointer).__name__,
        }

    # -- conversaciones ----------------------------------------------------

    def conversaciones(self) -> list[dict]:
        """Conversaciones con cuántas pausas esperan una decisión (⏸) y cuánto costaron sus pedidos."""
        salida = []
        for c in self.repo.listar_conversaciones(self.user_id):
            # Incluye los pedidos abiertos (en pausa), con su costo desde el checkpoint: el mismo número que el panel.
            pedidos = self.pedidos(c["conv_id"], limite=1000)
            salida.append({**c, "pendientes": len(self.agente.pendientes(conversacion_id=c["conv_id"])),
                           "tokens": sum((p["input_tokens"] or 0) + (p["output_tokens"] or 0) for p in pedidos),
                           "costo_usd": round(sum(p["costo_usd"] or 0 for p in pedidos), 6)})
        return salida

    def crear_conversacion(self) -> dict:
        with self.lock:
            conv_id = self.repo.crear_conversacion(self.user_id)
        return next(c for c in self.conversaciones() if c["conv_id"] == conv_id)

    def borrar_conversacion(self, conv_id: str) -> None:
        """Borra el chat y los pedidos, con sus checkpoints y su traza; perfil, CV y evaluaciones quedan."""
        with self.lock:
            self._conversacion(conv_id)
            self._borrar_rastro_de_runs(self.repo.listar_runs(self.user_id, conv_id=conv_id, limite=1_000_000)
                                        + self._ids_de_operaciones(conv_id))
            self.repo.borrar_conversacion(self.user_id, conv_id)

    def _ids_de_operaciones(self, conv_id: str | None = None) -> list[str]:
        """Las operaciones fuera del agente (CV, perfil, vacante pegada): su id es el `run_id` en la traza."""
        return [o["op_id"] for o in self.repo.operaciones(self.user_id, conv_id=conv_id, limite=1_000_000)]

    def _conversacion(self, conv_id: str) -> Conversacion:
        if conv_id not in {c["conv_id"] for c in self.repo.listar_conversaciones(self.user_id)}:
            raise KeyError(conv_id)
        return Conversacion(self.agente, conv_id)

    def sincronizar(self, conv_id: str) -> None:
        """Publica en el chat las pausas que no tienen su mensaje (p. ej. tras una caída). Escribe: es POST."""
        with self.lock:
            self._conversacion(conv_id).sincronizar_pendientes()

    def mensajes(self, conv_id: str, *, limite: int = 100, con_contacto: bool = False) -> list[dict]:
        """El chat, con lo que la interfaz necesita para dibujarlo. Solo lee (un GET no cambia estado).

        Cada mensaje suma `respondida` (ya tuvo respuesta: sin botones) y `activo` (si es la
        propuesta o el CV que espera decisión: la pausa con su versión y hash, C14 p18).
        """
        conversacion = self._conversacion(conv_id)
        mensajes = conversacion.mensajes(limite=limite)
        respondidas = {(m.get("datos") or {}).get("mensaje_id") for m in mensajes if m["tipo"] == "respondida"}
        salida = []
        for m in mensajes:
            if m["tipo"] == "respondida":
                continue
            activo = conversacion.activo(m)
            m = {**m, "respondida": m["id"] in respondidas, "activo": self._pendiente_publico(activo)}
            salida.append(m if con_contacto else _sin_contacto(m))
        return salida

    def _mensaje(self, conv_id: str, mensaje_id: int, tipo: str) -> dict:
        """El mensaje guardado (nunca uno armado por el cliente), que tiene que estar sin responder."""
        mensaje = self.repo.mensaje(self.user_id, mensaje_id, conv_id=conv_id)
        if mensaje is None or mensaje["tipo"] != tipo:
            raise KeyError(mensaje_id)
        if Conversacion(self.agente, conv_id).respondida(mensaje):
            raise TransicionInvalidaError("Ese mensaje ya se respondió")
        return mensaje

    # -- perfil: CV → borrador → confirmación (Write Gate, C10) -------------------

    def cargar_cv(self, conv_id: str, nombre: str, contenido: bytes) -> None:
        """CV adjunto: se leen PDF o DOCX de hasta 10 MB; un archivo ilegible queda como mensaje amable."""
        if Path(nombre).suffix.lower() not in EXTENSIONES_CV:
            raise EntradaInvalidaError("El CV tiene que ser PDF o DOCX")
        if len(contenido) > MAX_CV_BYTES:
            raise ArchivoGrandeError("El CV supera los 10 MB")
        with self.lock:
            conversacion = self._conversacion(conv_id)
            if conversacion.cargar_cv(nombre, contenido) == "error":
                raise ModeloNoDisponibleError(conversacion.mensajes(limite=1)[-1]["content"])

    def perfil_de_ejemplo(self, conv_id: str) -> None:
        """Solo en modo demo: el perfil ficticio, como formulario para revisar y confirmar."""
        if self.armado.modo_vivo:
            raise TransicionInvalidaError("El perfil de ejemplo es solo para el modo demo")
        with self.lock:
            self._conversacion(conv_id)._borrador(perfil_demo(), "Este es el perfil de ejemplo de la demo: "
                                                                  "revisalo y confirmá.")

    def editar_perfil(self, conv_id: str) -> None:
        with self.lock:
            conversacion = self._conversacion(conv_id)
            if self.agente.memory.cargar_perfil() is None:
                raise KeyError("perfil")
            conversacion.editar_perfil()

    def confirmar_perfil(self, conv_id: str, mensaje_id: int, perfil: dict, preferencias: dict) -> None:
        """El usuario confirmó el formulario: el servidor valida y recién ahí escribe en la memoria."""
        with self.lock:
            conversacion = self._conversacion(conv_id)
            mensaje = self._mensaje(conv_id, mensaje_id, "perfil_borrador")
            try:
                nuevo = Perfil.con_ids(perfil)
                nuevas = Preferencias.model_validate(preferencias)
            except (ValidationError, ValueError) as exc:
                raise EntradaInvalidaError(f"Revisá el formulario: {exc}") from exc
            conversacion.confirmar_perfil(mensaje, nuevo, nuevas)

    def perfil(self) -> dict:
        perfil = self.agente.memory.cargar_perfil()
        if perfil is None:
            raise KeyError("perfil")
        preferencias = self.agente.memory.cargar_preferencias()
        datos: dict[str, Any] = perfil.model_dump(mode="json", exclude={"contacto"})
        datos["contacto"] = "[oculto]" if perfil.contacto else None
        return {"perfil": datos, "preferencias": preferencias.model_dump(mode="json") if preferencias else None}

    # -- pedidos (runs) ------------------------------------------------------

    def pedir(self, conv_id: str, texto: str, *, al_progresar: Callable[[dict], None] | None = None) -> dict:
        """Mensaje del usuario: el agente trabaja hasta terminar o pausar (no hay cola, C14 p23)."""
        with self.lock:
            conversacion = self._conversacion(conv_id)
            respuesta = conversacion.pedir(texto, al_progresar=al_progresar)
            return self.leer_run(respuesta.run_id)

    def adaptar_cv(self, conv_id: str, vacante_id: str, *,
                   al_progresar: Callable[[dict], None] | None = None) -> dict:
        """Pedido explícito de adaptar el CV (el botón de una tarjeta)."""
        with self.lock:
            conversacion = self._conversacion(conv_id)
            vacante = self.repo.obtener_vacante(vacante_id)
            if vacante is None:
                raise KeyError(vacante_id)
            respuesta = conversacion.adaptar_cv(vacante, al_progresar=al_progresar)
            return self.leer_run(respuesta.run_id)

    def _verificar_run(self, run_id: str) -> None:
        if not self.repo.run_del_usuario(self.user_id, run_id):
            raise KeyError(run_id)

    def leer_run(self, run_id: str) -> dict:
        """Snapshot del pedido: cómo está ahora (C14 p17). No modifica nada."""
        self._verificar_run(run_id)
        snapshot = self.agente.estado(run_id)
        valores = snapshot["values"]
        pendiente = self.agente.pendiente(run_id)
        resumen = inspeccion.estado_legible(snapshot, input_usd_per_million=self.agente.settings.input_usd_per_million,
                                            output_usd_per_million=self.agente.settings.output_usd_per_million)
        if pendiente is not None:
            estado = "esperando_decision"
        elif snapshot["next"]:
            estado = "incompleto"  # se cortó a mitad (caída): se puede retomar desde el checkpoint
        elif valores.get("stop_reason") in _STOP_FALLIDO:
            estado = "fallido"
        else:
            estado = "terminado"
        return {
            "run_id": run_id,
            "thread_id": self.repo.thread_de(run_id),
            "conv_id": self.repo.conversacion_de_run(run_id),
            "objetivo": self.repo.objetivo_de_run(run_id),
            "estado": estado,
            "stop_reason": valores.get("stop_reason"),
            "respuesta": valores.get("answer") if estado != "esperando_decision" else None,
            "pendiente": self._pendiente_publico(pendiente),
            "pasos": resumen["pasos"],
            "tool_calls": resumen["tool_calls"],
            "tokens": resumen["tokens"],
            "costo_usd": resumen["costo_usd"],
            "proximo_nodo": resumen["proximo_nodo"],
        }

    @staticmethod
    def _pendiente_publico(pendiente: dict | None) -> dict | None:
        """La pausa con lo que hace falta para decidir: identidad, versión y hash (C14 p18).

        En la revisión del CV va el contenido: es lo que la persona tiene que ver para decidir
        (incluye el encabezado con su contacto, porque es su CV).
        """
        if pendiente is None:
            return None
        accion = pendiente["accion"]
        return {
            "tipo": pendiente["tipo"],
            "action_id": accion["action_id"],
            "version": accion["version"],
            "args_hash": accion["args_hash"],
            "tool": accion["tool_name"],
            "args": accion["args"],
            "motivo": accion["rationale"],
            "editables": sorted(CAMPOS_EDITABLES.get(pendiente["tipo"], set())),
            "vacante": pendiente.get("vacante"),
            "avisos": (pendiente.get("advertencias") or []) + (pendiente.get("problemas_pendientes") or []),
            "sugerencias": pendiente.get("sugerencias") or [],
            "diff": pendiente.get("diff"),
            "error": pendiente.get("error"),
        }

    def decidir(self, run_id: str, decision: HumanDecision, *,
                al_progresar: Callable[[dict], None] | None = None) -> dict:
        """Aplica aprobar / editar / rechazar sobre la pausa vigente.

        Antes de reanudar se valida, como `resume` de C14: si no hay pausa → transición
        inválida; si la decisión no cita la acción, versión y hash vigentes → obsoleta (409).
        La validación definitiva la vuelve a hacer el grafo con `apply_human_decision` (C11).
        """
        with self.lock:
            self._verificar_run(run_id)
            pendiente = self.agente.pendiente(run_id)
            if pendiente is None:
                raise TransicionInvalidaError("El pedido no está esperando una decisión")
            accion = ProposedAction(**pendiente["accion"])
            if decision.action_id != accion.action_id:
                raise DecisionMismatchError("action_id no coincide con la propuesta actual")
            if decision.proposal_version != accion.version or decision.args_hash != accion.args_hash:
                raise DecisionMismatchError(
                    f"La decisión es para la versión {decision.proposal_version}; la vigente es la {accion.version}")
            if decision.decision == "edit":
                editables = CAMPOS_EDITABLES.get(pendiente["tipo"], set())
                if not editables:
                    raise EntradaInvalidaError("Esta propuesta no se edita: aprobala o rechazala")
                fuera = set(decision.edited_args or {}) - editables
                if fuera:
                    raise EntradaInvalidaError("Campos no editables: " + ", ".join(sorted(fuera)))
            conversacion = Conversacion(self.agente, self.repo.conversacion_de_run(run_id))
            conversacion.responder_decision(run_id, decision, etiqueta=_etiqueta(pendiente["tipo"], decision),
                                            al_progresar=al_progresar)
            return self.leer_run(run_id)

    def eventos(self, run_id: str) -> list[dict]:
        """Historial de hechos del pedido (event log JSONL, ya sanitizado). Replay, no en vivo."""
        self._verificar_run(run_id)
        return self.agente.traces.read_all(run_id=run_id)

    # -- vacantes, feedback y CV --------------------------------------------------

    def vacantes(self, ids: list[str]) -> list[dict]:
        """Vacantes con su última evaluación, para dibujar las tarjetas (las que no existen se omiten)."""
        salida = []
        for vacante_id in ids:
            vacante = self.repo.obtener_vacante(vacante_id)
            if vacante is None:
                continue
            evaluacion = self.repo.ultima_evaluacion(self.user_id, vacante_id)
            salida.append({"vacante": vacante.model_dump(mode="json"),
                           "evaluacion": evaluacion.model_dump(mode="json") if evaluacion else None})
        return salida

    def pegar_vacante(self, conv_id: str, texto: str, url: str | None) -> dict:
        """Vacante pegada a mano: se registra, se evalúa y aparece como tarjeta en el chat."""
        with self.lock:
            conversacion = self._conversacion(conv_id)
            try:
                vacante = conversacion.pegar_vacante(texto, url)
            except VacanteManualError as exc:
                raise EntradaInvalidaError(str(exc)) from exc
            if vacante is None:
                raise ModeloNoDisponibleError(conversacion.mensajes(limite=1)[-1]["content"])
            return vacante.model_dump(mode="json")

    def feedback(self, conv_id: str, vacante_id: str, interes: bool, motivo: str | None) -> dict:
        """👍 / 👎 sobre una vacante. Si el motivo es una regla general, se pregunta en el chat."""
        with self.lock:
            conversacion = self._conversacion(conv_id)
            vacante = self.repo.obtener_vacante(vacante_id)
            if vacante is None:
                raise KeyError(vacante_id)
            propuesta = conversacion.feedback(vacante, interes, motivo)
            return {"pregunta": propuesta.pregunta if propuesta else None}

    def responder_preferencia(self, conv_id: str, mensaje_id: int, acepta: bool) -> None:
        """Sí / no a "¿lo tengo en cuenta de ahora en más?": solo con un sí se escribe (Write Gate)."""
        with self.lock:
            conversacion = self._conversacion(conv_id)
            conversacion.responder_preferencia(self._mensaje(conv_id, mensaje_id, "pregunta_preferencia"), acepta)

    def cvs(self) -> list[dict]:
        """Los CV adaptados que el usuario aceptó (última versión de cada vacante)."""
        salida = []
        for cv in self.repo.cvs_finales(self.user_id):
            vacante = self.repo.obtener_vacante(cv.vacante_id)
            salida.append({"vacante_id": cv.vacante_id, "version": cv.version,
                           "titulo": vacante.titulo if vacante else None,
                           "empresa": vacante.empresa if vacante else None,
                           "url": vacante.url if vacante else None})
        return salida

    def _cv_final(self, vacante_id: str):
        cv = self.repo.ultimo_cv(self.user_id, vacante_id, estado="final")
        if cv is None:
            raise KeyError(vacante_id)
        vacante = self.repo.obtener_vacante(vacante_id)
        nombre = f"CV_{(vacante.empresa if vacante else vacante_id)}".replace(" ", "_")[:60]
        return cv, nombre

    def cv_pdf(self, vacante_id: str) -> tuple[bytes, str]:
        cv, nombre = self._cv_final(vacante_id)
        return cv_a_pdf(cv.contenido, titulo=nombre), f"{nombre}.pdf"

    def cv_markdown(self, vacante_id: str) -> tuple[str, str]:
        cv, nombre = self._cv_final(vacante_id)
        return cv.contenido, f"{nombre}.md"

    # -- inspección y privacidad -------------------------------------------------

    def pedidos(self, conv_id: str, *, limite: int = 30) -> list[dict]:
        """Lo que costó la conversación, del más reciente al más viejo: los pedidos al agente (`tipo`
        "pedido"; los abiertos, con su costo desde el checkpoint) y lo que usó el modelo por fuera del
        agente (`tipo` "operacion": carga del CV, vacante pegada). La barra lateral suma esta misma
        lista, así su total coincide con la pestaña Pedidos del panel."""
        self._conversacion(conv_id)
        # Solo las que usan el modelo: perfil confirmado, feedback y preferencias cuestan 0 y están en la traza.
        salida = [{"run_id": o["op_id"], "tipo": "operacion", "objetivo": o["descripcion"],
                   "created_at": o["created_at"], "terminado_at": o["created_at"],
                   "input_tokens": o["input_tokens"], "output_tokens": o["output_tokens"],
                   "costo_usd": o["costo_usd"], "stop_reason": _RESULTADO_OPERACION.get(o["resultado"], o["resultado"])}
                  for o in self.repo.operaciones(self.user_id, conv_id=conv_id, limite=limite)
                  if o["tipo"] in _OPERACIONES_CON_MODELO]
        for fila in self.repo.pedidos(self.user_id, conv_id=conv_id, limite=limite):
            fila = {**fila, "tipo": "pedido"}
            if fila["costo_usd"] is None:  # en pausa o en curso: todavía no se cerró
                valores = self.agente.estado(fila["run_id"])["values"]
                fila = {**fila, "input_tokens": valores.get("input_tokens", 0) or 0,
                        "output_tokens": valores.get("output_tokens", 0) or 0,
                        "costo_usd": inspeccion.costo_usd(valores.get("input_tokens", 0) or 0,
                                                          valores.get("output_tokens", 0) or 0,
                                                          input_usd_per_million=self.agente.settings.input_usd_per_million,
                                                          output_usd_per_million=self.agente.settings.output_usd_per_million),
                        "stop_reason": "esperando tu decisión" if self.agente.pendiente(fila["run_id"]) else "en curso"}
            salida.append(fila)
        salida.sort(key=lambda f: f["created_at"], reverse=True)
        return salida[:limite]

    def inspeccion(self, conv_id: str) -> dict:
        """Lo que muestra el panel "🔍 Qué está haciendo Scout", del último pedido de la conversación.

        Todo sale de la traza y del checkpoint: el panel solo observa (como el laboratorio de C13).
        """
        self._conversacion(conv_id)
        memoria = inspeccion.memoria_legible(self.agente.memory)
        nodos = [n for n in self.agente.graph.get_graph().nodes if not n.startswith("__")]
        run_id = inspeccion.ultimo_run(self.repo, self.user_id, conv_id)
        # Lo que pasó fuera del agente en esta conversación (CV, perfil, vacante pegada), en orden.
        operaciones = set(self._ids_de_operaciones(conv_id))
        fuera = [e for e in self.agente.traces.read_all() if e["run_id"] in operaciones] if operaciones else []
        vacio = {"run_id": None, "thread_id": None, "objetivo": None, "traza": [], "estado": None, "contexto": None,
                 "memoria": memoria, "grafo": inspeccion.estado_del_grafo([], nodos=nodos), "modelo": [],
                 "resumen": None, "clases": {c: False for c in inspeccion.CLASES}, "decidido_por": [],
                 "pedidos": self.pedidos(conv_id), "fuera_del_agente": inspeccion.traza_legible(fuera)}
        if run_id is None:
            return vacio
        eventos = inspeccion.eventos_del_run(self.agente.traces, run_id)
        snapshot = self.agente.estado(run_id)
        estado = inspeccion.estado_legible(snapshot, input_usd_per_million=self.agente.settings.input_usd_per_million,
                                           output_usd_per_million=self.agente.settings.output_usd_per_million)
        return {**vacio, "run_id": run_id, "thread_id": self.repo.thread_de(run_id),
                "objetivo": self.repo.objetivo_de_run(run_id),
                "traza": inspeccion.traza_legible(eventos), "estado": estado,
                "contexto": inspeccion.contexto_del_ultimo_paso(eventos),
                "grafo": inspeccion.estado_del_grafo(eventos, nodos=nodos, proximos=snapshot["next"]),
                "modelo": inspeccion.llamadas_al_modelo(eventos),
                "resumen": inspeccion.resumen_del_pedido(eventos, estado),
                "clases": inspeccion.clases_en_uso(eventos),
                "decidido_por": inspeccion.decidido_por(eventos)}

    def _borrar_rastro_de_runs(self, run_ids: list[str]) -> None:
        """Lo que un pedido deja fuera del repo: su checkpoint (el State de LangGraph, que puede tener el
        CV en revisión) y sus eventos en la traza JSONL."""
        for run_id in run_ids:
            thread_id = self.repo.thread_de(run_id)
            if thread_id:
                self.agente.graph.checkpointer.delete_thread(thread_id)
        self.agente.traces.borrar_runs(set(run_ids))

    def _compactar_bases(self) -> None:
        """Que lo borrado no quede en el archivo: VACUUM reescribe la base sin las páginas viejas.

        Con WAL, VACUUM escribe la base nueva en el `-wal`; el checkpoint de **después** la pasa al
        archivo principal y vacía el `-wal`. (Verificado buscando los bytes: `tests/test_privacidad.py`.)
        """
        import sqlite3

        settings = self.agente.settings
        for ruta in (settings.memory_db_path, settings.vacancy_db_path):
            conn = sqlite3.connect(ruta, timeout=10, isolation_level=None)
            try:
                conn.execute("VACUUM")
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            finally:
                conn.close()
        conexion = getattr(self.agente, "_conn", None)  # la del checkpointer (SqliteSaver)
        if conexion is not None:
            conexion.commit()
            nivel, conexion.isolation_level = conexion.isolation_level, None
            try:
                conexion.execute("VACUUM")
                conexion.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            finally:
                conexion.isolation_level = nivel

    def borrar_todo(self) -> None:
        """Privacidad: borra **todo** lo del usuario. No se puede deshacer.

        Perfil, preferencias y feedback (memoria); conversaciones, pedidos, evaluaciones y CV adaptados
        (repo); el checkpoint de cada pedido y sus eventos en la traza; y compacta las bases para que
        no queden restos. Quedan las vacantes (datos públicos de las fuentes). Scout nunca guarda el
        archivo del CV original.
        """
        with self.lock:
            self._borrar_rastro_de_runs(self.repo.listar_runs(self.user_id, limite=1_000_000)
                                        + self._ids_de_operaciones())
            self.agente.memory.borrar_todo(purgar=True)
            self.repo.borrar_usuario(self.user_id)
            self._compactar_bases()


def _etiqueta(tipo: str, decision: HumanDecision) -> str:
    """Cómo queda la decisión en el chat. Si no la tomó la interfaz de Scout, se aclara."""
    if tipo == "aprobar_intencion":
        texto = ("✅ Sí, adaptalo" if decision.decision == "approve"
                 else "✖️ No" + (f": {decision.comment}" if decision.comment else ""))
    else:
        texto = {"approve": "✅ Acepto el CV", "edit": "✏️ Edité el CV", "reject": "🗑️ Descarto el CV"}[decision.decision]
    return texto if decision.actor == ACTOR_INTERFAZ else f"{texto} (desde {decision.actor})"
