"""Context engineering: qué entra al prompt, en qué orden y con qué presupuesto.

Basado en `context.py` de la Clase 10. *"El presupuesto se asigna; no se consume por
accidente"* (C10 p13): cada sección tiene prioridad y tope propio, se reserva espacio
para la respuesta y las secciones obligatorias (políticas, la vacante a evaluar) nunca
se descartan en silencio.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any

# Una sección parcial más chica que esto suele aportar ruido, no señal.
_MIN_TOKENS_FRAGMENTO = 24


def estimate_tokens(text: str) -> int:
    """Estima tokens con la regla de ~4 caracteres por token.

    Es una aproximación: alcanza para repartir el presupuesto. El costo real se mide
    con los tokens que informa el provider (`GenerationResult`).
    """
    text = str(text)
    return max(1, math.ceil(len(text) / 4)) if text else 0


def truncate_to_tokens(text: str, max_tokens: int) -> str:
    """Recorta un texto al presupuesto indicado y agrega `…` para que la pérdida se vea."""
    if max_tokens <= 0:
        return ""
    if estimate_tokens(text) <= max_tokens:
        return text
    max_chars = max(0, max_tokens * 4)
    if max_chars <= 1:
        return ""
    return text[: max_chars - 1].rstrip() + "…"


def deduplicate_text_blocks(blocks: list[str]) -> list[str]:
    """Elimina bloques repetidos (ignorando mayúsculas y espacios) preservando el orden."""
    seen: set[str] = set()
    result = []
    for block in blocks:
        normalized = " ".join(str(block).casefold().split())
        if normalized and normalized not in seen:
            seen.add(normalized)
            result.append(str(block))
    return result


@dataclass
class ContextItem:
    """Sección candidata a entrar al contexto.

    `priority` ordena importancia, `required` prohíbe descartarla y `max_tokens` limita
    cuánto puede ocupar esa sección.
    """

    name: str
    text: str
    priority: int
    required: bool = False
    allow_truncate: bool = True
    max_tokens: int | None = None


class ContextBuilder:
    """Arma el contexto bajo un presupuesto de entrada más una reserva de salida.

    El presupuesto se aplica sobre el texto renderizado real, incluidos los encabezados
    `## ...` y los separadores entre secciones.
    """

    def __init__(self, total_budget_tokens: int, reserve_output_tokens: int):
        """Args:
            total_budget_tokens: Presupuesto total de la llamada.
            reserve_output_tokens: Tokens reservados para la respuesta del modelo.
        """
        if total_budget_tokens <= 0 or reserve_output_tokens < 0:
            raise ValueError("El total debe ser positivo y la reserva no negativa")
        if total_budget_tokens <= reserve_output_tokens:
            raise ValueError("El presupuesto total debe superar la reserva de salida")
        self.total_budget_tokens = total_budget_tokens
        self.reserve_output_tokens = reserve_output_tokens
        self.items: list[ContextItem] = []

    @property
    def input_budget_tokens(self) -> int:
        """Tokens disponibles para el contexto de entrada."""
        return self.total_budget_tokens - self.reserve_output_tokens

    def add(
        self,
        name: str,
        text: str,
        *,
        priority: int,
        required: bool = False,
        allow_truncate: bool = True,
        max_tokens: int | None = None,
    ) -> None:
        """Agrega una sección candidata; la decisión de incluirla ocurre en `build`."""
        if max_tokens is not None and max_tokens <= 0:
            raise ValueError("max_tokens debe ser positivo")
        if not str(text).strip():
            return
        self.items.append(
            ContextItem(
                name=name,
                text=str(text).strip(),
                priority=priority,
                required=required,
                allow_truncate=allow_truncate,
                max_tokens=max_tokens,
            )
        )

    @staticmethod
    def _render_block(name: str, text: str) -> str:
        """Renderiza una sección tal como aparece en el prompt."""
        return f"## {name}\n{text}"

    def _fit_optional_text(self, *, name: str, text: str, rendered_parts: list[str]) -> str:
        """Busca (búsqueda binaria) el fragmento más largo que todavía entra en el presupuesto."""
        low, high, best = 0, estimate_tokens(text), ""
        while low <= high:
            mid = (low + high) // 2
            fragment = truncate_to_tokens(text, mid) if mid > 0 else ""
            projected = rendered_parts + ([self._render_block(name, fragment)] if fragment else [])
            if estimate_tokens("\n\n".join(projected)) <= self.input_budget_tokens:
                best, low = fragment, mid + 1
            else:
                high = mid - 1
        return best

    def build(self, *, orden: str = "prioridad") -> dict[str, Any]:
        """Construye el contexto respetando prioridad y presupuesto.

        Args:
            orden: Cómo se ordena el texto final. `prioridad` (por defecto): como se eligen.
                `insercion`: la prioridad decide qué entra, pero el texto respeta el orden en
                que se agregaron las secciones (el orden lógico de C10 p20: reglas → skill →
                memoria → conversación → pedido → observaciones).

        Returns:
            Diccionario con el texto renderizado, las secciones incluidas y descartadas
            (con motivo), tokens usados y tokens remanentes. Sirve para inspeccionar
            cuánto ocupa cada sección (DoD de C10).

        Raises:
            RuntimeError: Si una sección obligatoria no entra. Es preferible fallar a
                mandar un prompt que viola el contrato de contexto.
        """
        included: list[dict] = []
        dropped: list[dict] = []
        rendered_parts: list[str] = []

        ordered = sorted(self.items, key=lambda item: (not item.required, -item.priority, item.name))

        for item in ordered:
            text, truncated = item.text, False
            if item.max_tokens is not None and estimate_tokens(text) > item.max_tokens:
                if not item.allow_truncate:
                    if item.required:
                        raise RuntimeError(f"Límite local insuficiente: {item.name}")
                    dropped.append({"name": item.name, "reason": "section_limit", "priority": item.priority})
                    continue
                text, truncated = truncate_to_tokens(text, item.max_tokens), True

            previous_tokens = estimate_tokens("\n\n".join(rendered_parts))
            projected = rendered_parts + [self._render_block(item.name, text)]
            projected_tokens = estimate_tokens("\n\n".join(projected))

            if projected_tokens <= self.input_budget_tokens:
                rendered_parts = projected
                included.append({
                    "name": item.name,
                    "text": text,
                    "tokens": projected_tokens - previous_tokens,
                    "content_tokens": estimate_tokens(text),
                    "priority": item.priority,
                    "required": item.required,
                    "truncated": truncated,
                })
                continue

            if item.required:
                raise RuntimeError(f"Presupuesto insuficiente para sección obligatoria: {item.name}")

            if item.allow_truncate:
                fragment = self._fit_optional_text(name=item.name, text=text, rendered_parts=rendered_parts)
                if fragment and estimate_tokens(fragment) >= _MIN_TOKENS_FRAGMENTO:
                    rendered_parts = rendered_parts + [self._render_block(item.name, fragment)]
                    included.append({
                        "name": item.name,
                        "text": fragment,
                        "tokens": estimate_tokens("\n\n".join(rendered_parts)) - previous_tokens,
                        "content_tokens": estimate_tokens(fragment),
                        "priority": item.priority,
                        "required": item.required,
                        "truncated": True,
                    })
                    continue

            dropped.append({
                "name": item.name,
                "reason": "budget",
                "estimated_tokens": projected_tokens - previous_tokens,
                "priority": item.priority,
            })

        if orden == "insercion":
            posicion = {item.name: index for index, item in enumerate(self.items)}
            included.sort(key=lambda item: posicion[item["name"]])
            rendered_parts = [self._render_block(item["name"], item["text"]) for item in included]
        elif orden != "prioridad":
            raise ValueError("orden debe ser 'prioridad' o 'insercion'")
        rendered = "\n\n".join(rendered_parts)
        used = estimate_tokens(rendered)
        return {
            "text": rendered,
            "items": included,
            "dropped": dropped,
            "used_input_tokens": used,
            "input_budget_tokens": self.input_budget_tokens,
            "reserved_output_tokens": self.reserve_output_tokens,
            "remaining_input_tokens": self.input_budget_tokens - used,
        }


def compact_conversation(
    messages: list[dict],
    *,
    keep_last: int = 4,
    summary_item_chars: int = 180,
) -> dict[str, Any]:
    """Compacta el historial viejo del chat y conserva una ventana reciente intacta.

    Compactar es una operación con pérdida (C10 p14): por eso los mensajes recientes se
    mantienen completos y el estado del workflow nunca vive en el historial.

    Args:
        messages: Historial ordenado (`role`, `content`, opcional `kind`).
        keep_last: Mensajes recientes que no se resumen.
        summary_item_chars: Máximo de caracteres por mensaje viejo.

    Returns:
        `summary` (historial viejo compactado), `recent` (ventana intacta) y
        `compacted_count` (para observabilidad).
    """
    if keep_last < 0 or summary_item_chars <= 0:
        raise ValueError("keep_last debe ser >= 0 y summary_item_chars > 0")
    if len(messages) <= keep_last:
        return {"summary": "", "recent": list(messages), "compacted_count": 0}

    # -0 equivale a 0 en Python: se trata el caso explícitamente.
    old = messages[:-keep_last] if keep_last else messages
    recent = messages[-keep_last:] if keep_last else []
    lines = [
        f"- [{message.get('kind', 'context')}] {message.get('role', 'unknown')}: "
        f"{' '.join(str(message.get('content', '')).split())[:summary_item_chars]}"
        for message in old
    ]
    return {
        "summary": "Resumen acumulado:\n" + "\n".join(lines),
        "recent": recent,
        "compacted_count": len(old),
    }
