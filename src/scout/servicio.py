"""Servicio de aplicación de Scout: operaciones del caso de uso para cualquier cliente (C14).

Es el **servicio adaptador** de la Clase 14 (`CourseApplication` de `class14_service.py`):
ofrece operaciones útiles —crear una conversación, pedir, consultar un pedido, decidir, ver
eventos— y **no implementa HTTP** (eso es `api.py`) ni inventa otra máquina de estados:

- el agente (`ScoutAgent`) y su grafo de LangGraph deciden y ejecutan (C9-C11);
- `Conversacion` deja todo como mensajes del chat, así la app de Streamlit ve lo que se hizo
  por la API (C14 p24: "dos clientes, una única fuente de verdad");
- las transiciones de aprobación siguen siendo las de `hitl.py` (C11): acá solo se rechaza
  antes una decisión que ya se sabe obsoleta, para responder 409 (C14 p20).

Se prueba sin levantar ningún servidor (C14, "Comprobación 2: la capacidad funciona sin API").
"""

from __future__ import annotations

import os
import threading
from typing import Any, Callable

from .app_factory import AgenteArmado, crear_agente
from .chat import Conversacion
from .config import ScoutSettings
from .hitl import DecisionMismatchError, HumanDecision, ProposedAction
from .inspeccion import estado_legible

# Campos que un usuario puede editar en cada pausa (los mismos que acepta el grafo).
CAMPOS_EDITABLES = {"aprobar_intencion": set(), "revisar_cv": {"contenido"}}
# Por qué terminó un pedido sin éxito (estado "fallido").
_STOP_FALLIDO = {"unrecoverable_error"}


class TransicionInvalidaError(ValueError):
    """La operación no corresponde al estado del pedido (p. ej. decidir algo que no espera decisión)."""


class EntradaInvalidaError(ValueError):
    """El pedido está bien formado pero no se puede aplicar (p. ej. editar un campo no editable)."""


class NoListoError(RuntimeError):
    """El servicio no puede atender todavía (readiness, C14 p29)."""


def _sin_contacto(mensaje: dict) -> dict:
    """Los mensajes del perfil llevan el perfil completo: el contacto no sale por la API."""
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
        settings: Configuración; por defecto se lee del `.env` (mismo modo que la app).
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

    def close(self) -> None:
        self.agente.close()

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
        return {"status": "ready", "modo": self.armado.modo, "skills": skills}

    def arquitectura(self) -> dict:
        """Qué hay adentro, leído del código que corre (como `/api/architecture` de `agente_c13`)."""
        grafo = self.agente.graph.get_graph()
        return {
            "modo": self.armado.modo,
            "nodos": [n for n in grafo.nodes if not n.startswith("__")],
            "aristas": sorted({f"{e.source} -> {e.target}" for e in grafo.edges}),
            "tools": {nombre: tool.kind for nombre, tool in self.agente.registry.tools.items()},
            "skills": [{"nombre": s["name"], "version": s["version"], "tools": s["tool_hints"]}
                       for s in self.agente.skills.list_summaries()],
            "hitl": ["aprobar_intencion", "revisar_cv"],
            "checkpointer": type(self.agente.graph.checkpointer).__name__,
        }

    # -- conversaciones ----------------------------------------------------

    def conversaciones(self) -> list[dict]:
        return self.repo.listar_conversaciones(self.user_id)

    def crear_conversacion(self) -> dict:
        with self.lock:
            conv_id = self.repo.crear_conversacion(self.user_id)
        return next(c for c in self.conversaciones() if c["conv_id"] == conv_id)

    def _conversacion(self, conv_id: str) -> Conversacion:
        if conv_id not in {c["conv_id"] for c in self.conversaciones()}:
            raise KeyError(conv_id)
        return Conversacion(self.agente, conv_id)

    def mensajes(self, conv_id: str, *, limite: int = 100) -> list[dict]:
        """Chat de una conversación. Solo lee: no sincroniza ni migra nada (un GET no cambia estado)."""
        conversacion = self._conversacion(conv_id)
        return [_sin_contacto(m) for m in conversacion.mensajes(limite=limite)]

    # -- pedidos (runs) ------------------------------------------------------

    def pedir(self, conv_id: str, texto: str, *, al_progresar: Callable[[dict], None] | None = None) -> dict:
        """Mensaje del usuario: el agente trabaja hasta terminar o pausar (no hay cola, C14 p23)."""
        with self.lock:
            conversacion = self._conversacion(conv_id)
            respuesta = conversacion.pedir(texto, al_progresar=al_progresar)
            return self.leer_run(respuesta.run_id)

    def adaptar_cv(self, conv_id: str, vacante_id: str, *,
                   al_progresar: Callable[[dict], None] | None = None) -> dict:
        """Pedido explícito de adaptar el CV (como el botón de la app)."""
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
        resumen = estado_legible(snapshot, input_usd_per_million=self.agente.settings.input_usd_per_million,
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
        """La pausa con lo que hace falta para decidir: identidad, versión y hash (C14 p18)."""
        if pendiente is None:
            return None
        accion = pendiente["accion"]
        return {
            "tipo": pendiente["tipo"],
            "action_id": accion["action_id"],
            "version": accion["version"],
            "args_hash": accion["args_hash"],
            "tool": accion["tool_name"],
            # En la revisión del CV, el contenido es lo que la persona tiene que ver para decidir.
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
            etiqueta = _etiqueta(pendiente["tipo"], decision)
            conversacion.responder_decision(run_id, decision, etiqueta=etiqueta, al_progresar=al_progresar)
            return self.leer_run(run_id)

    def eventos(self, run_id: str) -> list[dict]:
        """Historial de hechos del pedido (event log JSONL, ya sanitizado). Replay, no en vivo."""
        self._verificar_run(run_id)
        return self.agente.traces.read_all(run_id=run_id)

    # -- memoria -------------------------------------------------------------

    def perfil(self) -> dict:
        perfil = self.agente.memory.cargar_perfil()
        if perfil is None:
            raise KeyError("perfil")
        preferencias = self.agente.memory.cargar_preferencias()
        datos: dict[str, Any] = perfil.model_dump(mode="json", exclude={"contacto"})
        datos["contacto"] = "[oculto]" if perfil.contacto else None
        return {"perfil": datos, "preferencias": preferencias.model_dump(mode="json") if preferencias else None}


def _etiqueta(tipo: str, decision: HumanDecision) -> str:
    """Cómo queda la decisión en el chat (la misma que escriben los botones de la app)."""
    if tipo == "aprobar_intencion":
        if decision.decision == "approve":
            return "✅ Sí, adaptalo (desde la API)"
        return "✖️ No" + (f": {decision.comment}" if decision.comment else "") + " (desde la API)"
    return {"approve": "✅ Acepto el CV", "edit": "✏️ Edité el CV", "reject": "🗑️ Descarto el CV"}[
        decision.decision] + " (desde la API)"
