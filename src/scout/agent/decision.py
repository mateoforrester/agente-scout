"""Decisión estructurada del agente en cada paso del loop.

Basado en `AgentDecision` del Agent Loop de la Clase 9: en cada vuelta el modelo propone
**una** cosa, usar una tool o terminar. La decisión es un dato que la aplicación valida,
no una acción ejecutada (C9 p5-6).
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator


class AgentDecision(BaseModel):
    """Lo que el modelo decide hacer a continuación."""

    action: Literal["tool", "final"]
    tool_name: str | None = None
    arguments: dict[str, Any] = Field(default_factory=dict)
    final_answer: str | None = None
    # Por qué lo decidió: queda en la traza para auditar el razonamiento (C9 p14).
    razon: str | None = None

    @model_validator(mode="after")
    def _coherencia(self) -> "AgentDecision":
        """Usar una tool exige su nombre; terminar exige una respuesta."""
        if self.action == "tool" and not self.tool_name:
            raise ValueError("una decisión de tipo tool requiere tool_name")
        if self.action == "final" and not self.final_answer:
            raise ValueError("una decisión final requiere final_answer")
        return self
