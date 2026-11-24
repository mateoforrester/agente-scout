"""Trazas de ejecución y costo por run.

Basado en `JsonlTraceStore` (Clase 3) y en `sanitize_for_trace` del Agent Loop (Clase 9).
Cada evento queda en una línea JSON con `run_id` y `session_id`. Antes de persistir, se
enmascaran claves sensibles: las trazas nunca guardan secretos (C9 p14, C13 p34).

Adaptado a Scout: se agregó el cálculo de costo por run a partir de los tokens que
informa el provider (tokenomics, C1).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any
import uuid

SENSITIVE_MARKERS = {"api_key", "apikey", "secret", "token", "password", "credential"}


def _es_sensible(key: Any, item: Any) -> bool:
    """Una clave con "token", "secret"… es sensible. Excepción: "token" con valor numérico.

    Un secreto es texto; un número bajo una clave con "token" es un conteo del modelo
    (`input_tokens`, `tokens` por sección del contexto): una métrica de costo que tiene que
    verse en la traza.
    """
    nombre = str(key).lower()
    if "token" in nombre and isinstance(item, (int, float)) and not isinstance(item, bool):
        return False
    return any(marker in nombre for marker in SENSITIVE_MARKERS)


def sanitize_for_trace(value: Any) -> Any:
    """Enmascara claves sensibles dentro de dicts y listas antes de persistir trazas."""
    if isinstance(value, dict):
        return {
            key: "***REDACTED***" if _es_sensible(key, item) else sanitize_for_trace(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [sanitize_for_trace(item) for item in value]
    return value


@dataclass(frozen=True)
class TraceEvent:
    """Un hecho observable de la ejecución."""

    event_id: str
    run_id: str
    session_id: str
    event: str
    timestamp: str
    payload: dict


class JsonlTraceStore:
    """Store de trazas append-only en JSONL."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def append(self, *, run_id: str, session_id: str, event: str, payload: dict) -> TraceEvent:
        """Agrega un evento (el payload se sanea antes de escribirse)."""
        item = TraceEvent(
            event_id=str(uuid.uuid4()),
            run_id=run_id,
            session_id=session_id,
            event=event,
            timestamp=datetime.now(timezone.utc).isoformat(),
            payload=sanitize_for_trace(payload),
        )
        with self.path.open("a", encoding="utf-8") as file:
            file.write(json.dumps(asdict(item), ensure_ascii=False, default=str) + "\n")
        return item

    def borrar_runs(self, run_ids: set[str]) -> int:
        """Saca de la traza todos los eventos de esos pedidos (privacidad: "borrar todo").

        Reescribe el archivo en uno temporal y lo reemplaza de una vez, así nunca queda a medias.

        Returns:
            Cantidad de eventos borrados.
        """
        if not self.path.exists() or not run_ids:
            return 0
        lineas = self.path.read_text(encoding="utf-8").splitlines()
        quedan = [linea for linea in lineas if linea.strip() and json.loads(linea)["run_id"] not in run_ids]
        temporal = self.path.with_suffix(".tmp")
        temporal.write_text("".join(linea + "\n" for linea in quedan), encoding="utf-8")
        temporal.replace(self.path)
        return len([l for l in lineas if l.strip()]) - len(quedan)

    def read_all(self, *, run_id: str | None = None) -> list[dict]:
        """Lee todos los eventos, opcionalmente filtrando por run."""
        if not self.path.exists():
            return []
        events = [
            json.loads(line)
            for line in self.path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        return [event for event in events if run_id is None or event["run_id"] == run_id]


def costo_usd(
    input_tokens: int,
    output_tokens: int,
    *,
    input_usd_per_million: float,
    output_usd_per_million: float,
) -> float:
    """Costo estimado de una o varias llamadas a partir de sus tokens."""
    return round(
        input_tokens * input_usd_per_million / 1_000_000
        + output_tokens * output_usd_per_million / 1_000_000,
        6,
    )
