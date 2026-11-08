import pytest

from scout.hitl import DecisionMismatchError, apply_human_decision, build_action, decision_for


def _propuesta():
    return build_action(
        tool_name="adaptar_cv",
        args={"vacante_id": "v1", "contenido": "CV v1"},
        rationale="Fit 85% y no viola restricciones",
        evidence_used=["stack Python coincide"],
    )


# Aprobar devuelve la misma propuesta: lo aprobado es exactamente lo que se revisó.
def test_aprobar():
    propuesta = _propuesta()
    outcome = apply_human_decision(propuesta, decision_for(propuesta, "approve", actor="usuario"))
    assert outcome.status == "approved" and outcome.action == propuesta


# Editar crea una versión nueva con otra clave de idempotencia; no equivale a aprobar.
def test_editar_crea_version_nueva():
    propuesta = _propuesta()
    outcome = apply_human_decision(
        propuesta,
        decision_for(propuesta, "edit", actor="usuario", edited_args={"contenido": "CV editado"}),
        editable_fields={"contenido"},
    )
    assert outcome.status == "edited"
    assert outcome.action.version == 2
    assert outcome.action.args["contenido"] == "CV editado"
    assert outcome.action.idempotency_key != propuesta.idempotency_key


# Una aprobación sobre una versión vieja se rechaza (DoD de C11).
def test_aprobacion_sobre_version_vieja():
    v1 = _propuesta()
    v2 = apply_human_decision(
        v1, decision_for(v1, "edit", actor="usuario", edited_args={"contenido": "otro"})
    ).action

    with pytest.raises(DecisionMismatchError):
        apply_human_decision(v2, decision_for(v1, "approve", actor="usuario"))


# No se pueden editar campos fuera de los permitidos (ej. cambiar la vacante).
def test_campo_no_editable():
    propuesta = _propuesta()
    with pytest.raises(ValueError):
        apply_human_decision(
            propuesta,
            decision_for(propuesta, "edit", actor="usuario", edited_args={"vacante_id": "v9"}),
            editable_fields={"contenido"},
        )


# Rechazar cierra la propuesta.
def test_rechazar():
    propuesta = _propuesta()
    outcome = apply_human_decision(
        propuesta, decision_for(propuesta, "reject", actor="usuario", comment="es presencial")
    )
    assert outcome.status == "rejected" and outcome.decision.comment == "es presencial"
