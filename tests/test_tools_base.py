import time

from pydantic import BaseModel, Field

from scout.tools import ExecutionContext, RetryableToolError, Tool, ToolCall, ToolPolicy, ToolRegistry, ToolResult


class BuscarArgs(BaseModel):
    consulta: str = Field(min_length=3)


def _registry() -> ToolRegistry:
    registry = ToolRegistry()
    registry.register(Tool(
        name="buscar",
        description="Busca vacantes.",
        kind="read",
        fn=lambda args: ToolResult(ok=True, content=f"busqué {args['consulta']}"),
        args_model=BuscarArgs,
    ))
    registry.register(Tool(
        name="adaptar_cv",
        description="Adapta el CV.",
        kind="draft",
        fn=lambda args: ToolResult(ok=True, content="cv listo"),
        authorize=lambda context, args: None if args.get("vacante_id") == "v1" else "Vacante no evaluada",
    ))
    return registry


def _run(registry, tool_name, arguments=None, **context):
    return registry.run(
        ToolCall(tool_name=tool_name, arguments=arguments or {}),
        context=ExecutionContext(user_id="user-1", **context),
        policy=ToolPolicy(),
    )


# Sin aprobación humana el modelo ni siquiera ve la tool de tipo draft (disponibilidad).
def test_draft_oculta_sin_aprobacion():
    registry = _registry()
    declarations = registry.function_declarations(
        context=ExecutionContext(user_id="user-1"), policy=ToolPolicy()
    )
    assert [d["name"] for d in declarations] == ["buscar"]


# Aunque el modelo la proponga igual, la llamada se bloquea: "nunca probar igual" (C9 p13).
def test_tool_no_disponible_se_bloquea():
    resultado = _run(_registry(), "adaptar_cv", {"vacante_id": "v1"})
    assert not resultado.ok and resultado.metadata["error_type"] == "unavailable_tool"


# Con aprobación se habilita, pero el guard revisa la llamada concreta.
def test_guard_autoriza_llamada_concreta():
    registry = _registry()
    assert _run(registry, "adaptar_cv", {"vacante_id": "v1"}, allow_drafts=True).ok
    rechazado = _run(registry, "adaptar_cv", {"vacante_id": "v9"}, allow_drafts=True)
    assert rechazado.metadata["error_type"] == "authorization_error"


# El rol solo_lectura nunca puede ejecutar drafts, aunque haya aprobación.
def test_rol_solo_lectura():
    resultado = _run(_registry(), "adaptar_cv", {"vacante_id": "v1"}, allow_drafts=True, role="solo_lectura")
    assert resultado.metadata["error_type"] == "unavailable_tool"


# Argumentos inválidos se rechazan antes del handler; tool inexistente también.
def test_validacion_y_tool_desconocida():
    registry = _registry()
    assert _run(registry, "buscar", {"consulta": "a"}).metadata["error_type"] == "validation_error"
    assert _run(registry, "volar").metadata["error_type"] == "unknown_tool"
    assert _run(registry, "buscar", {"consulta": "python"}).content == "busqué python"


# Timeout, error del handler y salida inválida vuelven como observation, no como excepción.
def test_fallas_del_handler_son_observations():
    registry = ToolRegistry()
    registry.register(Tool("lenta", "x", "read", fn=lambda args: time.sleep(0.5), timeout_s=0.05))
    registry.register(Tool("rota", "x", "read", fn=lambda args: 1 / 0))
    registry.register(Tool("mal_formada", "x", "read", fn=lambda args: {"sin": "ok"}))

    assert _run(registry, "lenta").metadata["error_type"] == "timeout"
    assert _run(registry, "rota").metadata["error_type"] == "ZeroDivisionError"
    assert _run(registry, "mal_formada").metadata["error_type"] == "output_validation_error"


# Solo los errores marcados como transitorios se reintentan.
def test_reintento_de_error_transitorio():
    intentos = []

    def inestable(args):
        intentos.append(1)
        if len(intentos) < 2:
            raise RetryableToolError("503")
        return ToolResult(ok=True, content="ok")

    registry = ToolRegistry()
    registry.register(Tool("inestable", "x", "read", fn=inestable, retries=2, backoff_s=0))
    resultado = _run(registry, "inestable")

    assert resultado.ok and resultado.metadata["attempt"] == 2


# Contrato uniforme (C9 p10): toda observation trae status y error_code, venga de la tool o
# del registry, y la decisión de autorización queda registrada (C9 p14).
def test_contrato_uniforme_y_autorizacion_en_la_salida():
    registry, policy = _registry(), ToolPolicy()
    contexto = ExecutionContext(user_id="u1", allow_drafts=True)

    ok = registry.run(ToolCall(tool_name="buscar", arguments={"consulta": "python"}), context=contexto, policy=policy)
    assert ok.metadata["status"] == "success" and ok.metadata["error_code"] is None and ok.metadata["authorized"]

    for llamada, codigo in [
        (ToolCall(tool_name="no_existe"), "unknown_tool"),
        (ToolCall(tool_name="buscar", arguments={"consulta": "x"}), "validation_error"),
        (ToolCall(tool_name="adaptar_cv", arguments={"vacante_id": "v2"}), "authorization_error"),
    ]:
        resultado = registry.run(llamada, context=contexto, policy=policy)
        assert resultado.metadata["status"] == "failed" and resultado.metadata["error_code"] == codigo

    denegada = registry.run(ToolCall(tool_name="adaptar_cv", arguments={"vacante_id": "v2"}), context=contexto, policy=policy)
    assert denegada.metadata["authorized"] is False and denegada.metadata["authorization_reason"] == "Vacante no evaluada"


# Guardar resultados del usuario (local_write) también requiere aprobación humana, como draft.
def test_local_write_requiere_aprobacion():
    registry, policy = ToolRegistry(), ToolPolicy()
    registry.register(Tool(name="guardar_cv", description="Guarda.", kind="local_write",
                           fn=lambda args: ToolResult(ok=True, content="ok"), idempotent=False))
    sin_aprobacion = ExecutionContext(user_id="u1")
    assert registry.function_declarations(context=sin_aprobacion, policy=policy) == []
    resultado = registry.run(ToolCall(tool_name="guardar_cv"), context=sin_aprobacion, policy=policy)
    assert resultado.metadata["error_code"] == "unavailable_tool"
    assert registry.run(ToolCall(tool_name="guardar_cv"), context=ExecutionContext(user_id="u1", allow_drafts=True),
                        policy=policy).ok
