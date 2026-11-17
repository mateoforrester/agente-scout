"""Contrato de tools, policy y registry del agente.

Basado en `tools.py` de la Clase 9. Mantiene la regla central: *"el modelo propone; la
aplicación valida, autoriza y ejecuta"*. Toda llamada pasa por el `ToolRegistry` en este
orden: **¿existe? → ¿está disponible? → ¿argumentos válidos? → ¿autorizada? → ejecutar**
(C9 p10-11). Disponibilidad no es autorización: la policy filtra qué ve el modelo y,
además, revisa cada llamada concreta.

Adaptado a Scout:
- Roles del dominio: `candidato` (uso normal) y `solo_lectura` (evaluaciones y demos donde
  no se debe generar nada). Ningún rol de Scout habilita `external_effect` ni `write`:
  Scout no envía nada fuera de la aplicación.
- `allow_drafts` se activa solo cuando hay aprobación humana o pedido explícito (HITL,
  C11): sin eso no se ejecutan tools `draft` (generar el CV) ni `local_write` (guardarlo
  como final). El agente nunca las ve: solo puede proponerlas.
- Se quitó el modo "sin policy" de la clase: en Scout toda llamada lleva contexto y policy.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeout
from time import perf_counter, sleep
from typing import Any, Callable, Literal

from pydantic import BaseModel, Field, ValidationError

# Qué tipo de operación hace una tool. La policy usa esta categoría para aplicar
# mínimo privilegio (C9 p12).
ToolKind = Literal["read", "compute", "local_write", "draft", "external_effect", "write"]
VALID_TOOL_KINDS = {"read", "compute", "local_write", "draft", "external_effect", "write"}

# Rol del contexto confiable. Lo construye la aplicación; nunca lo decide el modelo.
Role = Literal["candidato", "solo_lectura"]


class ExecutionContext(BaseModel):
    """Contexto confiable de ejecución, construido por la aplicación (no por el modelo)."""

    user_id: str
    role: Role = "candidato"
    allow_drafts: bool = False
    run_id: str = "run-local"
    # El usuario pidió adaptar el CV (skill `adaptacion-cv`): lo decide la app según el pedido,
    # nunca el modelo. Si no, una propuesta es iniciativa del agente y tiene reglas más estrictas.
    pidio_adaptar: bool = False


class ToolCall(BaseModel):
    """Llamada propuesta por el modelo: nombre de la tool + argumentos."""

    tool_name: str
    arguments: dict[str, Any] = Field(default_factory=dict)


class ToolResult(BaseModel):
    """Salida estable que el runtime convierte en una observation.

    `content` es el resumen corto que ve el modelo; `metadata` lleva el `status`
    (`success`/`partial`/`failed`), el `error_code` y los ids de los datos generados.
    """

    ok: bool
    content: str
    metadata: dict[str, Any] = Field(default_factory=dict)


def _fallo(content: str, error_code: str, **extra: Any) -> ToolResult:
    """Falla del runtime con el contrato uniforme de salida (C9 p10, C13 p33).

    Toda observation lleva `status` y `error_code`, venga de la tool o del registry, para
    que el agente y las métricas lean los errores siempre igual. `error_type` se conserva
    como alias del curso.
    """
    return ToolResult(
        ok=False,
        content=content,
        metadata={"status": "failed", "error_code": error_code, "error_type": error_code, **extra},
    )


# Margen entre el corte interno de una tool y el timeout del registry. La tool corta sola
# antes (cancelación cooperativa): cortar la espera desde afuera no detiene un thread ya
# iniciado, y una tool que sigue corriendo de fondo puede dejar efectos "fantasma" (notebook C9).
MARGEN_CORTE_S = 5.0


def deadline_interno(timeout_s: float) -> float:
    """Tiempo que la tool se da a sí misma para terminar, antes del timeout del registry."""
    return max(1.0, timeout_s - MARGEN_CORTE_S)


class RetryableToolError(RuntimeError):
    """Marca un fallo transitorio que sí admite reintento automático."""


# Guard de autorización de una llamada concreta: devuelve None si autoriza, o el motivo.
AuthorizationGuard = Callable[[ExecutionContext, dict[str, Any]], str | None]


class Tool:
    """Contrato completo de una capacidad del agente: lo que ve el modelo y lo que controla el runtime."""

    def __init__(
        self,
        name: str,
        description: str,
        kind: ToolKind,
        fn: Callable[[dict], ToolResult | dict],
        args_model: type[BaseModel] | None = None,
        timeout_s: float = 10.0,
        retries: int = 0,
        *,
        backoff_s: float = 0.05,
        idempotent: bool = True,
        visible_roles: set[Role] | None = None,
        authorize: AuthorizationGuard | None = None,
    ):
        """Configura una tool y sus controles operativos.

        Args:
            name: Identificador estable usado en las llamadas.
            description: Instrucción para el modelo: propósito, cuándo usarla y cuándo no.
            kind: Categoría para mínimo privilegio.
            fn: Handler que ejecuta la capacidad con los argumentos ya validados.
            args_model: Schema Pydantic de entrada; `None` acepta un dict libre.
            timeout_s: Espera máxima por ejecución.
            retries: Reintentos ante `RetryableToolError`.
            backoff_s: Espera base entre reintentos.
            idempotent: Si repetir la operación es seguro.
            visible_roles: Roles que pueden ver la tool; `None` no filtra.
            authorize: Guard opcional para autorizar cada llamada concreta.

        Raises:
            ValueError: Si la configuración es insegura o inválida.
        """
        if kind not in VALID_TOOL_KINDS:
            raise ValueError(f"{name}: kind desconocido: {kind}")
        if timeout_s <= 0:
            raise ValueError(f"{name}: timeout_s debe ser mayor que 0")
        if retries < 0 or backoff_s < 0:
            raise ValueError(f"{name}: retries y backoff_s no pueden ser negativos")
        if retries > 0 and not idempotent:
            raise ValueError(f"{name}: una tool no idempotente no puede tener reintentos automáticos")

        self.name = name
        self.description = description
        self.kind = kind
        self.fn = fn
        self.args_model = args_model
        self.timeout_s = timeout_s
        self.retries = retries
        self.backoff_s = backoff_s
        self.idempotent = idempotent
        self.visible_roles = visible_roles
        self.authorize_guard = authorize

    def function_declaration(self) -> dict:
        """Contrato que ve el modelo para function calling: nombre, descripción y JSON Schema.

        El handler, los permisos y los controles operativos no se exponen al modelo.
        """
        parameters = (
            self.args_model.model_json_schema()
            if self.args_model
            else {"type": "object", "properties": {}}
        )
        # Los `title` de Pydantic no aportan nada al modelo.
        parameters.pop("title", None)
        for prop in parameters.get("properties", {}).values():
            prop.pop("title", None)
        return {"name": self.name, "description": self.description, "parameters": parameters}


class ToolPolicy:
    """Decide qué tools ve el modelo y autoriza cada llamada concreta."""

    KINDS_BY_ROLE: dict[str, set[str]] = {
        "solo_lectura": {"read", "compute"},
        "candidato": {"read", "compute", "local_write", "draft"},
    }

    def allowed_tools(self, registry: "ToolRegistry", context: ExecutionContext) -> list[Tool]:
        """Tools visibles para un contexto (se calcula antes de llamar al modelo)."""
        return self.allowed_tools_from_list(list(registry.tools.values()), context)

    def allowed_tools_from_list(self, tools: list[Tool], context: ExecutionContext) -> list[Tool]:
        """Aplica rol, permisos del contexto y visibilidad a una lista de tools."""
        allowed_kinds = set(self.KINDS_BY_ROLE[context.role])
        if not context.allow_drafts:
            # Generar o guardar resultados del usuario requiere su aprobación (HITL).
            allowed_kinds -= {"draft", "local_write"}
        return [
            tool
            for tool in tools
            if tool.kind in allowed_kinds
            and (tool.visible_roles is None or context.role in tool.visible_roles)
        ]

    def authorize(self, context: ExecutionContext, tool: Tool, args: dict[str, Any]) -> str | None:
        """Autoriza una llamada concreta con argumentos ya validados.

        Returns:
            `None` si está autorizada; el motivo del rechazo si no.
        """
        if not self.allowed_tools_from_list([tool], context):
            return "La tool no está habilitada para este contexto."
        if tool.authorize_guard is not None:
            return tool.authorize_guard(context, args)
        return None


class ToolRegistry:
    """Registry con availability, validation, authorization, timeout y retry."""

    def __init__(self):
        self.tools: dict[str, Tool] = {}

    def register(self, tool: Tool) -> None:
        """Registra una tool.

        Raises:
            ValueError: Si el nombre ya estaba registrado.
        """
        if tool.name in self.tools:
            raise ValueError(f"Tool duplicada: {tool.name}")
        self.tools[tool.name] = tool

    def function_declarations(self, *, context: ExecutionContext, policy: ToolPolicy) -> list[dict]:
        """Declaraciones de las tools visibles en este contexto, listas para el modelo."""
        return [tool.function_declaration() for tool in policy.allowed_tools(self, context)]

    def run(self, call: ToolCall, *, context: ExecutionContext, policy: ToolPolicy) -> ToolResult:
        """Ejecuta una llamada atravesando todas las capas del runtime.

        Las fallas esperables nunca escapan: vuelven como `ToolResult` con `error_type`,
        para que el agente las vea como observation y decida qué hacer (C9 p13-14).
        """
        # 1. Registry: ¿existe?
        tool = self.tools.get(call.tool_name)
        if tool is None:
            return _fallo(f"Tool desconocida: {call.tool_name}", "unknown_tool")

        # 2. Availability: ¿se expone en este contexto?
        if tool not in policy.allowed_tools(self, context):
            return _fallo(f"Tool no disponible en este contexto: {tool.name}", "unavailable_tool",
                          tool=tool.name, role=context.role, kind=tool.kind)

        # 3. Validation: ¿los argumentos tienen forma válida?
        try:
            args = (
                tool.args_model.model_validate(call.arguments).model_dump()
                if tool.args_model
                else dict(call.arguments)
            )
        except ValidationError as exc:
            return _fallo("Argumentos inválidos", "validation_error", tool=tool.name,
                          details=exc.errors(include_url=False))

        # 4. Authorization: ¿esta llamada concreta está permitida?
        # La decisión de autorización queda en la observation, sea cual sea (C9 p14).
        denial = policy.authorize(context, tool, args)
        if denial:
            return _fallo(denial, "authorization_error", tool=tool.name, authorized=False, authorization_reason=denial)

        # 5. Execution. Solo `RetryableToolError` habilita otro intento.
        last_retryable: RetryableToolError | None = None
        for attempt in range(1, tool.retries + 2):
            if attempt > 1:
                sleep(tool.backoff_s * (2 ** (attempt - 2)))

            executor = ThreadPoolExecutor(max_workers=1)
            started = perf_counter()
            try:
                future = executor.submit(tool.fn, args)
                raw_result = future.result(timeout=tool.timeout_s)
                elapsed_ms = (perf_counter() - started) * 1000
                # El output también se valida: un handler mal formado no contamina el loop.
                try:
                    result = ToolResult.model_validate(raw_result)
                except ValidationError as exc:
                    return _fallo(f"Salida inválida de {tool.name}", "output_validation_error", tool=tool.name,
                                  details=exc.errors(include_url=False))
                result.metadata = {
                    "status": "success" if result.ok else "failed",
                    "error_code": None if result.ok else "tool_error",
                    **result.metadata,
                    "authorized": True,
                    "tool": tool.name,
                    "kind": tool.kind,
                    "attempt": attempt,
                    "latency_ms": round(elapsed_ms, 2),
                }
                return result

            except FuturesTimeout:
                # Cortar la espera no detiene un thread ya iniciado: por eso un timeout
                # nunca se reintenta automáticamente.
                future.cancel()
                return _fallo(f"Timeout ejecutando {tool.name}", "timeout", tool=tool.name,
                              timeout_s=tool.timeout_s, authorized=True)
            except RetryableToolError as exc:
                last_retryable = exc
                if attempt > tool.retries:
                    break
            except Exception as exc:
                # Un error no marcado como transitorio no se repite: puede ser determinístico.
                return _fallo(f"Error controlado: {exc}", type(exc).__name__, tool=tool.name,
                              retryable=False, authorized=True)
            finally:
                executor.shutdown(wait=False, cancel_futures=True)

        return _fallo(f"Se agotaron los reintentos: {last_retryable}", "retry_exhausted", tool=tool.name,
                      attempts=tool.retries + 1, authorized=True)
