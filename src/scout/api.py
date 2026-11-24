"""API HTTP de Scout con FastAPI (C14): la frontera de entrada al agente.

Como `class14_api.py` del curso: cada endpoint valida el JSON con Pydantic, llama **una**
operación de `ScoutService` y traduce los errores de dominio a códigos HTTP. La lógica del
agente no vive acá. La interfaz de Streamlit es un cliente más de esta API: no importa el agente
(C14 p5, p24-25).

Uso (desde `scout/`):
    uvicorn scout.api:app --app-dir src --port 8000      # Swagger en http://localhost:8000/docs

Límites (C14 p30): sin autenticación (solo 127.0.0.1, un usuario); un solo worker (SQLite +
lock); `POST` espera a que el agente termine o pause (no hay cola). Las variantes `/stream`
mandan el progreso **en vivo** por SSE; `/eventos/stream` es un replay de lo guardado (C14 p22).
"""

from __future__ import annotations

from contextlib import asynccontextmanager
import json
import logging
import queue
import threading
from typing import Any, Callable, Literal

from fastapi import FastAPI, File, HTTPException, Query, Response, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .hitl import DecisionMismatchError, HumanDecision
from .servicio import (VERSION, ArchivoGrandeError, EntradaInvalidaError, ModeloNoDisponibleError, NoListoError,
                       ScoutService, TransicionInvalidaError)

log = logging.getLogger("scout.api")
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
        _servicio.close()  # espera al pedido en curso antes de cerrar la base


app = FastAPI(
    title="Scout · API",
    version=VERSION,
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
    """Decisión humana sobre la pausa vigente: se copian `action_id`, `version` y `args_hash`
    de `GET /runs/{run_id}` (C14 p20: nunca un hash inventado)."""

    decision: Literal["approve", "edit", "reject"]
    actor: str = Field(default="usuario-api", min_length=2, max_length=40)
    action_id: str = Field(min_length=1)
    proposal_version: int = Field(ge=1)
    args_hash: str = Field(min_length=1)
    edited_args: dict[str, Any] | None = None
    comment: str = Field(default="", max_length=500)

    @model_validator(mode="after")
    def _editar_requiere_cambios(self) -> "DecisionIn":
        # Validación entre campos, como `StartRun` del agente de referencia de C13.
        if self.decision == "edit" and not self.edited_args:
            raise ValueError("edit requiere edited_args (por ejemplo {\"contenido\": \"...\"})")
        return self

    def a_decision(self) -> HumanDecision:
        return HumanDecision(**self.model_dump())


class ConfirmarPerfilIn(BaseModel):
    """El formulario del perfil tal como lo completó la persona; el servidor lo valida."""

    mensaje_id: int
    perfil: dict[str, Any]
    preferencias: dict[str, Any]


class FeedbackIn(BaseModel):
    vacante_id: str = Field(min_length=1)
    interes: bool
    motivo: str | None = Field(default=None, max_length=500)


class RespuestaPreferenciaIn(BaseModel):
    mensaje_id: int
    acepta: bool


class VacanteManualIn(BaseModel):
    texto: str = Field(min_length=1, max_length=20000)
    url: str | None = Field(default=None, max_length=1000)


# ---------------------------------------------------------------------------
# Contratos de salida (C14 p10: Pydantic define también las respuestas esperadas)
# ---------------------------------------------------------------------------

class _Abierto(BaseModel):
    model_config = ConfigDict(extra="allow")


class ListoOut(BaseModel):
    status: str
    servicio: str
    version: str
    modo: str
    skills: dict[str, str]


class PendienteOut(BaseModel):
    tipo: Literal["aprobar_intencion", "revisar_cv"]
    action_id: str
    version: int
    args_hash: str
    tool: str
    args: dict[str, Any]
    motivo: str
    editables: list[str]
    vacante: dict[str, Any] | None = None
    avisos: list[str] = []
    sugerencias: list[str] = []
    diff: str | None = None
    error: str | None = None


class RunOut(BaseModel):
    run_id: str
    thread_id: str | None
    conv_id: str | None
    objetivo: str | None
    estado: Literal["esperando_decision", "terminado", "fallido", "incompleto"]
    stop_reason: str | None
    respuesta: str | None
    pendiente: PendienteOut | None
    pasos: int
    tool_calls: int
    tokens: str
    costo_usd: float
    proximo_nodo: str


class ConversacionOut(BaseModel):
    conv_id: str
    titulo: str | None
    created_at: str
    updated_at: str
    mensajes: int
    pendientes: int
    tokens: int
    costo_usd: float


class MensajeOut(BaseModel):
    id: int
    role: str
    content: str
    run_id: str | None
    tipo: str
    datos: dict[str, Any] | None
    respondida: bool
    activo: PendienteOut | None


class VacanteConEvaluacionOut(BaseModel):
    vacante: dict[str, Any]
    evaluacion: dict[str, Any] | None


class FeedbackOut(BaseModel):
    pregunta: str | None


class CvOut(BaseModel):
    vacante_id: str
    version: int
    titulo: str | None
    empresa: str | None
    url: str | None


class GrafoOut(BaseModel):
    nodos: dict[str, Literal["corriendo", "hecho", "esperando", "error", "sin_ejecutar"]]
    aristas: list[list[str]]


class InspeccionOut(BaseModel):
    """El panel "Qué está haciendo Scout": sale de la traza y del checkpoint (solo observa)."""

    run_id: str | None
    thread_id: str | None
    objetivo: str | None
    traza: list[dict[str, Any]]
    estado: dict[str, Any] | None
    contexto: dict[str, Any] | None
    memoria: list[dict[str, Any]]
    grafo: GrafoOut
    modelo: list[dict[str, Any]]
    resumen: dict[str, Any] | None
    clases: dict[str, bool]
    decidido_por: list[dict[str, str]]
    pedidos: list[dict[str, Any]]
    fuera_del_agente: list[dict[str, Any]] = []  # carga del CV, perfil confirmado, vacante pegada


# ---------------------------------------------------------------------------
# Errores de dominio → HTTP
# ---------------------------------------------------------------------------

def a_error_http(exc: Exception) -> HTTPException:
    """Inexistente = 404, conflicto con el estado = 409, no aplicable = 422, demasiado grande = 413,
    el modelo no respondió = 503 (una dependencia no disponible, C14 p13)."""
    if isinstance(exc, KeyError):
        return HTTPException(status_code=404, detail="No existe el recurso")
    if isinstance(exc, ArchivoGrandeError):
        return HTTPException(status_code=413, detail=str(exc))
    if isinstance(exc, EntradaInvalidaError):
        return HTTPException(status_code=422, detail=str(exc))
    if isinstance(exc, (DecisionMismatchError, TransicionInvalidaError)):
        return HTTPException(status_code=409, detail=str(exc))
    if isinstance(exc, ModeloNoDisponibleError):
        return HTTPException(status_code=503, detail=str(exc))
    return HTTPException(status_code=500, detail="Error interno")


_ERRORES = (KeyError, ArchivoGrandeError, EntradaInvalidaError, DecisionMismatchError, TransicionInvalidaError,
            ModeloNoDisponibleError)
_R503 = {503: {"description": "Gemini no respondió (cuota, saturación o falla); el chat lo explica"}}
_R404 = {404: {"description": "No existe"}}
_R409 = {409: {"description": "Contradice el estado (versión vieja, ya respondido, sin pausa)"}}
_R422 = {422: {"description": "El JSON no cumple el contrato o no se puede aplicar"}}


def _llamar(operacion: Callable[[], Any]) -> Any:
    try:
        return operacion()
    except _ERRORES as exc:
        raise a_error_http(exc) from exc


def _sse(evento: str, datos: Any) -> str:
    return f"event: {evento}\ndata: {json.dumps(datos, ensure_ascii=False, default=str)}\n\n"


def _en_vivo(operacion: Callable[..., dict]) -> StreamingResponse:
    """Corre una operación del servicio y manda su progreso por SSE **mientras** trabaja.

    Eventos (`event:` de SSE): `progreso` (aviso legible), `nodo` (corriendo / hecho / esperando /
    error), `skill`, `modelo` (tokens y ms de cada decisión) y `tool` (inicio y fin).

    El agente corre en un thread; cada evento pasa por una cola al generador que responde. Si el
    cliente se va, el agente termina igual y lo hecho queda guardado (el state está en el backend,
    C14 p16). Termina con `pausado` o `terminado` (el mismo JSON que `GET /runs/{id}`) o con
    `run_error` (sin detalle interno; el detalle va al log del servidor).
    """
    cola: queue.Queue = queue.Queue()

    def trabajar() -> None:
        try:
            cola.put(("fin", operacion(al_progresar=lambda evento: cola.put(("evento", evento)))))
        except _ERRORES as exc:
            cola.put(("error", a_error_http(exc).detail))
        except Exception as exc:  # noqa: BLE001 - al cliente va el tipo; el detalle, al log
            log.exception("Falla durante un pedido en vivo")
            cola.put(("error", type(exc).__name__))

    threading.Thread(target=trabajar, daemon=True).start()

    def eventos():
        while True:
            tipo, valor = cola.get()
            if tipo == "evento":
                yield _sse(valor.get("tipo") or "progreso", valor)
            elif tipo == "fin":
                yield _sse("pausado" if valor["estado"] == "esperando_decision" else "terminado", valor)
                return
            else:
                yield _sse("run_error", {"error": valor})
                return

    return StreamingResponse(eventos(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


def _conversacion_existe(conv_id: str) -> None:
    """404 antes de abrir un stream (después ya se mandó el 200)."""
    servicio = obtener_servicio()
    if conv_id not in {c["conv_id"] for c in servicio.repo.listar_conversaciones(servicio.user_id)}:
        raise a_error_http(KeyError(conv_id))


# ---------------------------------------------------------------------------
# Salud y arquitectura
# ---------------------------------------------------------------------------

@app.get("/health/live", tags=["salud"])
def salud_vivo() -> dict:
    """¿El proceso está vivo?"""
    return {"status": "ok"}


@app.get("/health/ready", tags=["salud"], response_model=ListoOut,
         responses={503: {"description": "No puede atender todavía"}})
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
# Conversaciones
# ---------------------------------------------------------------------------

@app.get("/conversaciones", tags=["conversaciones"], response_model=list[ConversacionOut])
def listar_conversaciones() -> list[dict]:
    """Conversaciones del usuario, con cuántas pausas esperan una decisión (⏸)."""
    return obtener_servicio().conversaciones()


@app.post("/conversaciones", status_code=201, tags=["conversaciones"], response_model=ConversacionOut)
def crear_conversacion() -> dict:
    """Una conversación nueva (el perfil y los CV se comparten entre todas)."""
    return obtener_servicio().crear_conversacion()


@app.delete("/conversaciones/{conv_id}", status_code=204, tags=["conversaciones"], responses=_R404)
def borrar_conversacion(conv_id: str) -> Response:
    """Borra el chat y los pedidos. Perfil, evaluaciones y CV quedan (son del usuario)."""
    _llamar(lambda: obtener_servicio().borrar_conversacion(conv_id))
    return Response(status_code=204)


@app.get("/conversaciones/{conv_id}/mensajes", tags=["conversaciones"], response_model=list[MensajeOut],
         responses=_R404)
def mensajes(conv_id: str, con_contacto: bool = Query(False, description="Solo para prellenar el formulario")) -> list[dict]:
    """El chat, con `respondida` y la pausa `activo` (versión y hash) de cada mensaje. Solo lee."""
    return _llamar(lambda: obtener_servicio().mensajes(conv_id, con_contacto=con_contacto))


@app.post("/conversaciones/{conv_id}/sincronizar", tags=["conversaciones"], responses=_R404)
def sincronizar(conv_id: str) -> dict:
    """Publica en el chat las pausas que quedaron sin mensaje (por ejemplo, tras una caída)."""
    _llamar(lambda: obtener_servicio().sincronizar(conv_id))
    return {"ok": True}


# ---------------------------------------------------------------------------
# Perfil (onboarding en el chat)
# ---------------------------------------------------------------------------

@app.post("/conversaciones/{conv_id}/cv", status_code=201, tags=["perfil"],
          responses={**_R404, **_R422, **_R503, 413: {"description": "Más de 10 MB"}})
def cargar_cv(conv_id: str, archivo: UploadFile = File(...)) -> dict:
    """CV adjunto (PDF o DOCX): se ocultan los datos personales y aparece el formulario en el chat."""
    # `def` y no `async def`: leer el CV llama a Gemini con su propio event loop (`correr_async`),
    # que no puede correr dentro del loop del servidor. FastAPI corre un `def` en un thread aparte.
    contenido = archivo.file.read(10 * 1024 * 1024 + 1)  # un byte más del máximo, para detectar el exceso
    _llamar(lambda: obtener_servicio().cargar_cv(conv_id, archivo.filename or "cv", contenido))
    return {"ok": True}


@app.post("/conversaciones/{conv_id}/perfil/demo", status_code=201, tags=["perfil"], responses={**_R404, **_R409})
def perfil_de_ejemplo(conv_id: str) -> dict:
    """Solo en modo demo: el perfil ficticio como formulario para confirmar."""
    _llamar(lambda: obtener_servicio().perfil_de_ejemplo(conv_id))
    return {"ok": True}


@app.post("/conversaciones/{conv_id}/perfil/edicion", status_code=201, tags=["perfil"], responses=_R404)
def editar_perfil(conv_id: str) -> dict:
    """Muestra el perfil confirmado como formulario en el chat."""
    _llamar(lambda: obtener_servicio().editar_perfil(conv_id))
    return {"ok": True}


@app.post("/conversaciones/{conv_id}/perfil/confirmacion", tags=["perfil"], responses={**_R404, **_R409, **_R422})
def confirmar_perfil(conv_id: str, payload: ConfirmarPerfilIn) -> dict:
    """La persona confirmó el formulario: recién ahora se escribe en la memoria (Write Gate, C10)."""
    _llamar(lambda: obtener_servicio().confirmar_perfil(conv_id, payload.mensaje_id, payload.perfil,
                                                         payload.preferencias))
    return {"ok": True}


@app.get("/perfil", tags=["perfil"], responses=_R404)
def perfil() -> dict:
    """Perfil y preferencias confirmados (memoria persistente). El contacto no se devuelve."""
    return _llamar(lambda: obtener_servicio().perfil())


# ---------------------------------------------------------------------------
# Pedidos (runs)
# ---------------------------------------------------------------------------

@app.post("/conversaciones/{conv_id}/pedidos", status_code=201, tags=["ejecuciones"], response_model=RunOut,
          responses={**_R404, **_R422})
def pedir(conv_id: str, payload: PedidoIn) -> dict:
    """Un mensaje al agente. Responde cuando termina o cuando pausa esperando tu decisión."""
    return _llamar(lambda: obtener_servicio().pedir(conv_id, payload.texto))


@app.post("/conversaciones/{conv_id}/pedidos/stream", tags=["ejecuciones"], responses=_R404)
def pedir_en_vivo(conv_id: str, payload: PedidoIn) -> StreamingResponse:
    """Lo mismo, pero con el progreso **en vivo** por SSE (`curl -N`)."""
    _conversacion_existe(conv_id)
    servicio = obtener_servicio()
    return _en_vivo(lambda al_progresar: servicio.pedir(conv_id, payload.texto, al_progresar=al_progresar))


@app.post("/conversaciones/{conv_id}/adaptaciones", status_code=201, tags=["ejecuciones"], response_model=RunOut,
          responses=_R404)
def adaptar_cv(conv_id: str, payload: AdaptarIn) -> dict:
    """Pedido explícito de adaptar el CV para una vacante (el botón de la tarjeta)."""
    return _llamar(lambda: obtener_servicio().adaptar_cv(conv_id, payload.vacante_id))


@app.post("/conversaciones/{conv_id}/adaptaciones/stream", tags=["ejecuciones"], responses=_R404)
def adaptar_cv_en_vivo(conv_id: str, payload: AdaptarIn) -> StreamingResponse:
    """Lo mismo, con el progreso en vivo."""
    _conversacion_existe(conv_id)
    servicio = obtener_servicio()
    return _en_vivo(lambda al_progresar: servicio.adaptar_cv(conv_id, payload.vacante_id, al_progresar=al_progresar))


@app.get("/runs/{run_id}", tags=["ejecuciones"], response_model=RunOut, responses=_R404)
def leer_run(run_id: str) -> dict:
    """Cómo está ahora el pedido (snapshot del checkpoint) y, si pausó, qué espera."""
    return _llamar(lambda: obtener_servicio().leer_run(run_id))


# ---------------------------------------------------------------------------
# Supervisión humana (HITL de C11 por HTTP)
# ---------------------------------------------------------------------------

@app.post("/runs/{run_id}/decisiones", tags=["supervisión"], response_model=RunOut,
          responses={**_R404, **_R409, **_R422})
def decidir(run_id: str, payload: DecisionIn) -> dict:
    """Aprobar, editar o rechazar la pausa vigente. 409 si la versión o el hash son viejos."""
    return _llamar(lambda: obtener_servicio().decidir(run_id, payload.a_decision()))


@app.post("/runs/{run_id}/decisiones/stream", tags=["supervisión"], responses=_R404)
def decidir_en_vivo(run_id: str, payload: DecisionIn) -> StreamingResponse:
    """Lo mismo, con el progreso en vivo (por ejemplo, mientras genera el CV)."""
    servicio = obtener_servicio()
    if not servicio.repo.run_del_usuario(servicio.user_id, run_id):
        raise a_error_http(KeyError(run_id))
    return _en_vivo(lambda al_progresar: servicio.decidir(run_id, payload.a_decision(), al_progresar=al_progresar))


# ---------------------------------------------------------------------------
# Vacantes, feedback y CV
# ---------------------------------------------------------------------------

@app.get("/vacantes", tags=["vacantes"], response_model=list[VacanteConEvaluacionOut])
def vacantes(ids: str = Query(..., description="Ids separados por coma")) -> list[dict]:
    """Vacantes con su última evaluación (para dibujar las tarjetas de una vez)."""
    return obtener_servicio().vacantes([i for i in ids.split(",") if i])


@app.post("/conversaciones/{conv_id}/vacantes", status_code=201, tags=["vacantes"],
          responses={**_R404, **_R422, **_R503})
def pegar_vacante(conv_id: str, payload: VacanteManualIn) -> dict:
    """Vacante pegada a mano: se registra, se evalúa y aparece como tarjeta en el chat."""
    return _llamar(lambda: obtener_servicio().pegar_vacante(conv_id, payload.texto, payload.url))


@app.post("/conversaciones/{conv_id}/feedback", tags=["vacantes"], response_model=FeedbackOut, responses=_R404)
def feedback(conv_id: str, payload: FeedbackIn) -> dict:
    """👍 / 👎 sobre una vacante; si el motivo es una regla general, queda una pregunta en el chat."""
    return _llamar(lambda: obtener_servicio().feedback(conv_id, payload.vacante_id, payload.interes, payload.motivo))


@app.post("/conversaciones/{conv_id}/preferencias/respuesta", tags=["vacantes"], responses={**_R404, **_R409})
def responder_preferencia(conv_id: str, payload: RespuestaPreferenciaIn) -> dict:
    """Sí / no a "¿lo tengo en cuenta de ahora en más?" (solo con un sí se guarda)."""
    _llamar(lambda: obtener_servicio().responder_preferencia(conv_id, payload.mensaje_id, payload.acepta))
    return {"ok": True}


@app.get("/cvs", tags=["cv"], response_model=list[CvOut])
def cvs() -> list[dict]:
    """Los CV adaptados que aceptaste (última versión de cada vacante)."""
    return obtener_servicio().cvs()


@app.get("/cvs/{vacante_id}/pdf", tags=["cv"], responses={**_R404, 200: {"content": {"application/pdf": {}}}})
def cv_pdf(vacante_id: str) -> Response:
    """El CV aceptado en PDF (el mismo Markdown que revisaste)."""
    contenido, nombre = _llamar(lambda: obtener_servicio().cv_pdf(vacante_id))
    return Response(contenido, media_type="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="{nombre}"'})


@app.get("/cvs/{vacante_id}/markdown", tags=["cv"], responses={**_R404, 200: {"content": {"text/markdown": {}}}})
def cv_markdown(vacante_id: str) -> Response:
    """El CV aceptado en Markdown."""
    contenido, nombre = _llamar(lambda: obtener_servicio().cv_markdown(vacante_id))
    return Response(contenido, media_type="text/markdown; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{nombre}"'})


# ---------------------------------------------------------------------------
# Observación e inspección
# ---------------------------------------------------------------------------

@app.get("/runs/{run_id}/eventos", tags=["observación"], responses=_R404)
def eventos(run_id: str) -> list[dict]:
    """Qué pasó en el pedido: el event log (sin CV, contacto ni secretos)."""
    return _llamar(lambda: obtener_servicio().eventos(run_id))


@app.get("/runs/{run_id}/eventos/stream", tags=["observación"], responses=_R404)
def eventos_replay(run_id: str) -> StreamingResponse:
    """Los mismos eventos en formato SSE. Es un **replay**: reproduce lo guardado y termina."""
    guardados = _llamar(lambda: obtener_servicio().eventos(run_id))
    return StreamingResponse((_sse(e["event"], e) for e in guardados), media_type="text/event-stream")


@app.get("/conversaciones/{conv_id}/pedidos", tags=["observación"], responses=_R404)
def pedidos(conv_id: str) -> list[dict]:
    """Lo que costó la conversación: los pedidos al agente y lo que usó el modelo fuera de él (carga del CV,
    vacante pegada), con tokens, costo y cómo terminó cada uno. Suma lo mismo que la barra lateral."""
    return _llamar(lambda: obtener_servicio().pedidos(conv_id))


@app.get("/conversaciones/{conv_id}/inspeccion", tags=["observación"], response_model=InspeccionOut,
         responses=_R404)
def inspeccion(conv_id: str) -> dict:
    """El panel "🔍 Qué está haciendo Scout": traza, state, contexto y memoria del último pedido."""
    return _llamar(lambda: obtener_servicio().inspeccion(conv_id))


@app.delete("/datos", status_code=204, tags=["privacidad"],
            responses={422: {"description": "Falta confirmar=true"}})
def borrar_todo(confirmar: bool = Query(False, description="Tiene que ser true: borra todo")) -> Response:
    """Borra perfil, preferencias, chat, evaluaciones y CV del usuario. No se puede deshacer."""
    if not confirmar:
        raise HTTPException(status_code=422, detail="Para borrar todo hay que mandar confirmar=true")
    obtener_servicio().borrar_todo()
    return Response(status_code=204)
