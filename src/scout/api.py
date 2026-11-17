"""API HTTP de Scout con FastAPI (C14): traduce HTTP a las operaciones del servicio.

Como `class14_api.py` del curso: cada endpoint valida el JSON con Pydantic, llama **una**
operación de `ScoutService` y traduce los errores de dominio a códigos HTTP. La lógica del
agente no vive acá: si mañana cambia la interfaz, el agente no cambia (C14 p5-9).

Uso (desde `scout/`):
    uvicorn scout.api:app --app-dir src --port 8000      # Swagger en http://localhost:8000/docs

Límites (C14 p30): sin autenticación (usar solo en 127.0.0.1, con un usuario); un solo worker
(SQLite + lock); `POST` espera a que el agente termine o pause (no hay cola de background).
Para ver el progreso mientras trabaja están las variantes `/stream` (SSE en vivo, como el
agente de referencia de C13); `/eventos/stream` es un replay de lo ya guardado (C14 p22).
"""

from __future__ import annotations

from contextlib import asynccontextmanager
import json
import queue
import threading
from typing import Any, Callable, Literal

from fastapi import FastAPI, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, model_validator

from .hitl import DecisionMismatchError, HumanDecision
from .servicio import EntradaInvalidaError, NoListoError, ScoutService, TransicionInvalidaError

_servicio: ScoutService | None = None


def obtener_servicio() -> ScoutService:
    """El servicio del proceso (se crea al arrancar; los tests pueden reemplazarlo)."""
    global _servicio
    if _servicio is None:
        _servicio = ScoutService()
    return _servicio


def usar_servicio(servicio: ScoutService | None) -> None:
    """Inyecta un servicio (tests, con datos en una carpeta temporal)."""
    global _servicio
    _servicio = servicio


@asynccontextmanager
async def _ciclo_de_vida(_app: FastAPI):
    obtener_servicio()
    yield
    if _servicio is not None:
        _servicio.close()


app = FastAPI(
    title="Scout · API",
    version="1.0",
    description="Asistente de búsqueda laboral. Busca, evalúa y adapta el CV con aprobación humana; "
                "**nunca se postula por el usuario**. Uso local, sin autenticación.",
    lifespan=_ciclo_de_vida,
)


# ---------------------------------------------------------------------------
# Contratos de entrada (Pydantic → 422 si no cumplen, antes de llegar al servicio)
# ---------------------------------------------------------------------------

class PedidoIn(BaseModel):
    texto: str = Field(min_length=1, max_length=2000, examples=["buscame algo de atención al cliente remoto"])


class AdaptarIn(BaseModel):
    vacante_id: str = Field(min_length=1)


class DecisionIn(BaseModel):
    """Decisión humana sobre la pausa vigente: se copia `action_id`, `version` y `args_hash`
    de `GET /runs/{run_id}` (C14 p20: nunca un hash inventado)."""

    decision: Literal["approve", "edit", "reject"]
    actor: str = Field(default="usuario-api", min_length=2)
    action_id: str = Field(min_length=1)
    proposal_version: int = Field(ge=1)
    args_hash: str = Field(min_length=1)
    edited_args: dict[str, Any] | None = None
    comment: str = ""

    @model_validator(mode="after")
    def _editar_requiere_cambios(self) -> "DecisionIn":
        # Validación entre campos, como `StartRun` del agente de referencia de C13.
        if self.decision == "edit" and not self.edited_args:
            raise ValueError("edit requiere edited_args (por ejemplo {\"contenido\": \"...\"})")
        return self

    def a_decision(self) -> HumanDecision:
        return HumanDecision(**self.model_dump())


def a_error_http(exc: Exception) -> HTTPException:
    """Traduce errores de dominio: inexistente = 404, conflicto = 409, no aplicable = 422."""
    if isinstance(exc, KeyError):
        return HTTPException(status_code=404, detail="No existe el recurso")
    if isinstance(exc, EntradaInvalidaError):
        return HTTPException(status_code=422, detail=str(exc))
    if isinstance(exc, (DecisionMismatchError, TransicionInvalidaError)):
        return HTTPException(status_code=409, detail=str(exc))
    return HTTPException(status_code=500, detail="Error interno")


_ERRORES_DE_DOMINIO = (KeyError, EntradaInvalidaError, DecisionMismatchError, TransicionInvalidaError)


def _sse(evento: str, datos: Any) -> str:
    return f"event: {evento}\ndata: {json.dumps(datos, ensure_ascii=False, default=str)}\n\n"


def _en_vivo(operacion: Callable[..., dict]) -> StreamingResponse:
    """Corre una operación del servicio y manda su progreso por SSE **mientras** trabaja.

    El agente corre en un thread; cada evento de progreso pasa por una cola al generador que
    responde. Termina con `pausado` o `terminado` (el mismo JSON que `GET /runs/{id}`) o con
    `run_error` (sin detalle interno).
    """
    cola: queue.Queue = queue.Queue()

    def trabajar() -> None:
        try:
            cola.put(("fin", operacion(al_progresar=lambda evento: cola.put(("evento", evento)))))
        except _ERRORES_DE_DOMINIO as exc:
            cola.put(("error", a_error_http(exc).detail))
        except Exception as exc:  # noqa: BLE001 - se informa el tipo, nunca el detalle interno
            cola.put(("error", type(exc).__name__))

    threading.Thread(target=trabajar, daemon=True).start()

    def eventos():
        while True:
            tipo, valor = cola.get()
            if tipo == "evento":
                yield _sse("progreso" if valor.get("tipo") == "progreso" else "nodo", valor)
            elif tipo == "fin":
                yield _sse("pausado" if valor["estado"] == "esperando_decision" else "terminado", valor)
                return
            else:
                yield _sse("run_error", {"error": valor})
                return

    return StreamingResponse(eventos(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


# ---------------------------------------------------------------------------
# Salud y arquitectura
# ---------------------------------------------------------------------------

@app.get("/health/live", tags=["salud"])
def salud_vivo() -> dict:
    """¿El proceso está vivo?"""
    return {"status": "ok"}


@app.get("/health/ready", tags=["salud"])
def salud_listo() -> dict:
    """¿Puede atender? Skills, base de datos y, en modo real, la API key (503 si no)."""
    try:
        return obtener_servicio().listo()
    except NoListoError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.get("/arquitectura", tags=["salud"])
def arquitectura() -> dict:
    """Nodos y aristas del grafo, tools y skills, leídos del código que corre."""
    return obtener_servicio().arquitectura()


# ---------------------------------------------------------------------------
# Conversaciones y pedidos
# ---------------------------------------------------------------------------

@app.get("/conversaciones", tags=["conversaciones"])
def listar_conversaciones() -> list[dict]:
    return obtener_servicio().conversaciones()


@app.post("/conversaciones", status_code=201, tags=["conversaciones"])
def crear_conversacion() -> dict:
    return obtener_servicio().crear_conversacion()


@app.get("/conversaciones/{conv_id}/mensajes", tags=["conversaciones"])
def mensajes(conv_id: str) -> list[dict]:
    """El chat de la conversación (el mismo que muestra la app). Solo lee."""
    try:
        return obtener_servicio().mensajes(conv_id)
    except KeyError as exc:
        raise a_error_http(exc) from exc


@app.post("/conversaciones/{conv_id}/pedidos", status_code=201, tags=["ejecuciones"])
def pedir(conv_id: str, payload: PedidoIn) -> dict:
    """Un mensaje al agente. Responde cuando termina o cuando pausa esperando tu decisión."""
    try:
        return obtener_servicio().pedir(conv_id, payload.texto)
    except _ERRORES_DE_DOMINIO as exc:
        raise a_error_http(exc) from exc


@app.post("/conversaciones/{conv_id}/pedidos/stream", tags=["ejecuciones"])
def pedir_en_vivo(conv_id: str, payload: PedidoIn) -> StreamingResponse:
    """Lo mismo, pero con el progreso **en vivo** por SSE (`curl -N`)."""
    servicio = obtener_servicio()
    # El 404 se responde antes de abrir el stream (después ya se mandó el 200).
    if conv_id not in {c["conv_id"] for c in servicio.conversaciones()}:
        raise a_error_http(KeyError(conv_id))
    return _en_vivo(lambda al_progresar: servicio.pedir(conv_id, payload.texto, al_progresar=al_progresar))


@app.post("/conversaciones/{conv_id}/adaptaciones", status_code=201, tags=["ejecuciones"])
def adaptar_cv(conv_id: str, payload: AdaptarIn) -> dict:
    """Pedido explícito de adaptar el CV para una vacante ya evaluada (como el botón de la app)."""
    try:
        return obtener_servicio().adaptar_cv(conv_id, payload.vacante_id)
    except _ERRORES_DE_DOMINIO as exc:
        raise a_error_http(exc) from exc


@app.get("/runs/{run_id}", tags=["ejecuciones"])
def leer_run(run_id: str) -> dict:
    """Cómo está ahora el pedido (snapshot del checkpoint) y, si pausó, qué espera."""
    try:
        return obtener_servicio().leer_run(run_id)
    except KeyError as exc:
        raise a_error_http(exc) from exc


# ---------------------------------------------------------------------------
# Supervisión humana (HITL de C11 por HTTP)
# ---------------------------------------------------------------------------

@app.post("/runs/{run_id}/decisiones", tags=["supervisión"])
def decidir(run_id: str, payload: DecisionIn) -> dict:
    """Aprobar, editar o rechazar la pausa vigente. 409 si la versión o el hash son viejos."""
    try:
        return obtener_servicio().decidir(run_id, payload.a_decision())
    except _ERRORES_DE_DOMINIO as exc:
        raise a_error_http(exc) from exc


@app.post("/runs/{run_id}/decisiones/stream", tags=["supervisión"])
def decidir_en_vivo(run_id: str, payload: DecisionIn) -> StreamingResponse:
    """Lo mismo, con el progreso en vivo (por ejemplo, mientras genera el CV)."""
    servicio = obtener_servicio()
    if not servicio.repo.run_del_usuario(servicio.user_id, run_id):
        raise a_error_http(KeyError(run_id))
    return _en_vivo(lambda al_progresar: servicio.decidir(run_id, payload.a_decision(), al_progresar=al_progresar))


# ---------------------------------------------------------------------------
# Observación: eventos guardados (JSON y replay SSE)
# ---------------------------------------------------------------------------

@app.get("/runs/{run_id}/eventos", tags=["observación"])
def eventos(run_id: str) -> list[dict]:
    """Qué pasó en el pedido: el event log (sin CV, contacto ni secretos)."""
    try:
        return obtener_servicio().eventos(run_id)
    except KeyError as exc:
        raise a_error_http(exc) from exc


@app.get("/runs/{run_id}/eventos/stream", tags=["observación"])
def eventos_replay(run_id: str) -> StreamingResponse:
    """Los mismos eventos en formato SSE. Es un **replay**: reproduce lo guardado y termina."""
    try:
        guardados = obtener_servicio().eventos(run_id)
    except KeyError as exc:
        raise a_error_http(exc) from exc
    return StreamingResponse((_sse(e["event"], e) for e in guardados), media_type="text/event-stream")


@app.get("/perfil", tags=["memoria"])
def perfil() -> dict:
    """Perfil y preferencias confirmados (memoria persistente). El contacto no se devuelve."""
    try:
        return obtener_servicio().perfil()
    except KeyError as exc:
        raise a_error_http(exc) from exc
