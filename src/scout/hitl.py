"""Contrato de Human-in-the-Loop: propuestas versionadas y decisiones humanas.

Basado en `hitl.py` de la Clase 11. Conserva sus garantías (C11 p9-15):
- Una aprobación autoriza **una propuesta concreta** (`action_id` + versión + `args_hash`),
  no "todo el run": una decisión sobre una versión vieja se rechaza.
- **Edit** crea una versión nueva que vuelve a revisión; nunca equivale a aprobar.
- **Reject** cierra la propuesta sin ejecutar nada.
- Cada efecto tiene una `idempotency_key` propia: un doble click no lo repite.

Adaptado a Scout: la pausa, el estado y los checkpoints los maneja LangGraph
(`interrupt()` + `SqliteSaver`), así que no se incluyen `AgentRunState` ni el
`JsonCheckpointStore` didáctico de la clase. Este módulo queda como la lógica pura de
propuestas y decisiones, fácil de testear y usada desde los nodos del grafo.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from typing import Any, Literal
import uuid

from pydantic import BaseModel, Field

DecisionKind = Literal["approve", "edit", "reject"]
RiskLevel = Literal["low", "medium", "high"]
DecisionOrigin = Literal["review", "explicit_request"]


def canonical_hash(value: Any) -> str:
    """Huella SHA-256 estable de un valor JSON-serializable.

    Liga una aprobación a los argumentos exactos que la persona revisó.
    """
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


class ProposedAction(BaseModel):
    """Acción preparada pero no ejecutada, pendiente de decisión humana."""

    action_id: str = Field(default_factory=lambda: "act-" + str(uuid.uuid4()))
    tool_name: str
    args: dict[str, Any]
    rationale: str
    evidence_used: list[str] = Field(default_factory=list)
    risk_level: RiskLevel = "medium"
    version: int = Field(default=1, ge=1)
    args_hash: str
    idempotency_key: str


class HumanDecision(BaseModel):
    """Decisión estructurada del usuario sobre una propuesta concreta."""

    decision: DecisionKind
    actor: str = Field(min_length=2)
    action_id: str
    proposal_version: int = Field(ge=1)
    args_hash: str
    edited_args: dict[str, Any] | None = None
    comment: str = ""
    origin: DecisionOrigin = "review"


class DecisionMismatchError(ValueError):
    """La decisión no apunta a la propuesta vigente (otra acción, versión o argumentos)."""


def build_action(
    *,
    tool_name: str,
    args: dict[str, Any],
    rationale: str,
    evidence_used: list[str] | None = None,
    risk_level: RiskLevel = "medium",
    action_id: str | None = None,
    version: int = 1,
) -> ProposedAction:
    """Construye una propuesta versionada antes de ejecutar nada.

    Args:
        tool_name: Tool que realizaría la acción.
        args: Argumentos exactos que el usuario va a ver y aprobar.
        rationale: Por qué el agente propone la acción.
        evidence_used: Evidencia que fundamenta la propuesta.
        risk_level: Riesgo visible para la revisión.
        action_id: Identidad estable de la acción; se crea si falta.
        version: Versión de la propuesta.

    Returns:
        `ProposedAction` con hash de argumentos y clave de idempotencia.
    """
    action_id = action_id or "act-" + str(uuid.uuid4())
    args_hash = canonical_hash(args)
    return ProposedAction(
        action_id=action_id,
        tool_name=tool_name,
        args=dict(args),
        rationale=rationale,
        evidence_used=list(evidence_used or []),
        risk_level=risk_level,
        version=version,
        args_hash=args_hash,
        # La clave identifica el EFECTO EXACTO: una edición (v2) tiene su propia clave.
        idempotency_key=f"{tool_name}:{action_id}:v{version}:{args_hash}",
    )


def decision_for(
    action: ProposedAction,
    decision: DecisionKind,
    *,
    actor: str,
    edited_args: dict[str, Any] | None = None,
    comment: str = "",
    origin: DecisionOrigin = "review",
) -> HumanDecision:
    """Arma una `HumanDecision` ligada a la versión vigente de una propuesta.

    Lo usa la interfaz al traducir un click (aprobar / editar / rechazar) en dato.
    """
    return HumanDecision(
        decision=decision,
        actor=actor,
        action_id=action.action_id,
        proposal_version=action.version,
        args_hash=action.args_hash,
        edited_args=edited_args,
        comment=comment,
        origin=origin,
    )


@dataclass(frozen=True)
class DecisionOutcome:
    """Resultado de aplicar una decisión: qué pasó y cuál es la propuesta vigente."""

    status: Literal["approved", "edited", "rejected"]
    action: ProposedAction
    decision: HumanDecision


def apply_human_decision(
    action: ProposedAction,
    decision_payload: dict[str, Any] | HumanDecision,
    *,
    editable_fields: set[str] | None = None,
) -> DecisionOutcome:
    """Aplica `approve`, `edit` o `reject` sobre la propuesta vigente.

    Args:
        action: Propuesta pendiente.
        decision_payload: Decisión del usuario (dict o `HumanDecision`).
        editable_fields: Campos que un `edit` puede cambiar. `None` = todos los
            argumentos; set vacío = la propuesta no se puede editar.

    Returns:
        `DecisionOutcome`. En `edit`, `action` es la nueva versión, que vuelve a revisión.

    Raises:
        DecisionMismatchError: Si la decisión apunta a otra propuesta o a una versión vieja.
        ValueError: Si un `edit` no trae cambios o toca campos no editables.
    """
    decision = (
        decision_payload
        if isinstance(decision_payload, HumanDecision)
        else HumanDecision.model_validate(decision_payload)
    )
    if decision.action_id != action.action_id:
        raise DecisionMismatchError("action_id no coincide con la propuesta actual")
    if decision.proposal_version != action.version:
        raise DecisionMismatchError("proposal_version obsoleta")
    if decision.args_hash != action.args_hash:
        raise DecisionMismatchError("args_hash no coincide con la propuesta actual")

    if decision.decision == "reject":
        return DecisionOutcome("rejected", action, decision)

    if decision.decision == "edit":
        if not decision.edited_args:
            raise ValueError("edit requiere edited_args")
        allowed = set(action.args) if editable_fields is None else set(editable_fields)
        forbidden = set(decision.edited_args) - allowed
        if forbidden:
            raise ValueError("campos no editables: " + ", ".join(sorted(forbidden)))
        new_action = build_action(
            tool_name=action.tool_name,
            args={**action.args, **decision.edited_args},
            rationale=action.rationale,
            evidence_used=action.evidence_used,
            risk_level=action.risk_level,
            action_id=action.action_id,
            version=action.version + 1,
        )
        return DecisionOutcome("edited", new_action, decision)

    return DecisionOutcome("approved", action, decision)
