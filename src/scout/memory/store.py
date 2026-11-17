"""Memoria persistente con gobierno: Write Gate, scope, provenance, TTL y supersede.

Basado en `memory.py` de la Clase 10 (SQLite). Conserva sus garantías:
- **Write Gate**: no persiste datos sensibles, no confirmados, transitorios ni resultados
  crudos de tools (C10 p17-19).
- **Scope**: el aislamiento por usuario lo aplica el store, no el modelo (C10 p20).
- **Provenance**: cada recuerdo guarda `source`, `confidence`, `priority` y vigencia.
- **Supersede**: reemplazar un recuerdo es atómico y preserva el historial.

Adaptado a Scout: el scope es `user_id` + `project_id` + `session_id` (se quitó
`course_id`, propio del ejemplo de clase) y se agregó `purge_scope` para que el usuario
pueda borrar definitivamente sus datos.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sqlite3
from typing import Any
from uuid import uuid4

SECRET_MARKERS = {
    "password",
    "passwd",
    "secret",
    "token",
    "api_key",
    "apikey",
    "credential",
    "private_key",
}

# Tipos que pertenecen a la ejecución y no a la memoria durable.
_KINDS_NO_DURABLES = {"transient", "tool_result", "raw_evidence"}


def utc_now() -> datetime:
    """Hora actual en UTC con timezone explícito."""
    return datetime.now(timezone.utc)


def _iso(value: datetime | None) -> str | None:
    """Serializa a ISO-8601 UTC; exige timezone explícito."""
    if value is None:
        return None
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Usá datetime con timezone explícito")
    return value.astimezone(timezone.utc).isoformat()


def _parse_iso(value: str | None) -> datetime | None:
    """Reconstruye un datetime ISO-8601."""
    return datetime.fromisoformat(value) if value else None


def _tokens(text: str) -> set[str]:
    """Tokenización léxica para el ranking de recuperación."""
    return {token for token in re.findall(r"\w+", str(text).casefold()) if len(token) > 1}


@dataclass(frozen=True)
class MemoryScope:
    """Namespace de aislamiento. `session_id` vacío = el dato sobrevive entre sesiones."""

    user_id: str
    project_id: str = ""
    session_id: str = ""


@dataclass(frozen=True)
class MemoryCandidate:
    """Dato candidato a persistirse, con las señales que necesita el Write Gate."""

    kind: str
    key: str
    value: Any
    source: str
    confirmed: bool = False
    durable: bool = False
    sensitive: bool = False
    persist_allowed: bool = True
    confidence: float = 1.0
    priority: int = 5
    expires_at: datetime | None = None


@dataclass(frozen=True)
class MemoryWriteDecision:
    """Resultado explicable del Write Gate."""

    accepted: bool
    reason: str


def evaluate_write(candidate: MemoryCandidate) -> MemoryWriteDecision:
    """Write Gate: decide si un candidato puede persistirse y explica por qué.

    Rechaza datos no permitidos, sensibles, no confirmados, transitorios o de tipos que
    pertenecen a la ejecución (resultados de tools, evidencia cruda).
    """
    key = candidate.key.casefold()
    if not candidate.persist_allowed:
        return MemoryWriteDecision(False, "persistencia no permitida")
    if candidate.sensitive or any(marker in key for marker in SECRET_MARKERS):
        return MemoryWriteDecision(False, "dato sensible")
    if not candidate.confirmed:
        return MemoryWriteDecision(False, "dato no confirmado")
    if not candidate.durable:
        return MemoryWriteDecision(False, "dato transitorio")
    if candidate.kind in _KINDS_NO_DURABLES:
        return MemoryWriteDecision(False, "tipo no apto para memoria estable")
    return MemoryWriteDecision(True, "aceptado")


_SCHEMA = """
CREATE TABLE IF NOT EXISTS memory (
    memory_id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    session_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    key TEXT NOT NULL,
    value_json TEXT NOT NULL,
    source TEXT NOT NULL,
    confidence REAL NOT NULL,
    priority INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    expires_at TEXT,
    supersedes TEXT,
    status TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_memory_scope ON memory (user_id, project_id, session_id, status);
"""


class MemoryStore:
    """Store SQLite con aislamiento, provenance, TTL y ciclo de vida explícito."""

    def __init__(self, path: str | Path):
        """Crea/abre la base y asegura el schema."""
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connection() as conn:
            # WAL: lectores y un escritor a la vez, entre procesos (queda guardado en el archivo).
            conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript(_SCHEMA)

    @contextmanager
    def _connection(self):
        """Abre una conexión, confirma o revierte la transacción y siempre cierra."""
        # timeout = espera si otro proceso (la API o la app) está escribiendo (C14: dos procesos).
        conn = sqlite3.connect(self.path, timeout=10)
        conn.row_factory = sqlite3.Row
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    @staticmethod
    def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
        item = dict(row)
        item["value"] = json.loads(item.pop("value_json"))
        return item

    def _insert_active(
        self,
        conn: sqlite3.Connection,
        *,
        scope: MemoryScope,
        candidate: MemoryCandidate,
        supersedes: str | None,
        now: datetime,
    ) -> str:
        """Inserta un recuerdo activo dentro de una transacción ya abierta."""
        memory_id = "mem_" + uuid4().hex[:12]
        conn.execute(
            """
            INSERT INTO memory (
                memory_id, user_id, project_id, session_id, kind, key, value_json, source,
                confidence, priority, created_at, updated_at, expires_at, supersedes, status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active')
            """,
            (
                memory_id,
                scope.user_id,
                scope.project_id,
                scope.session_id,
                candidate.kind,
                candidate.key,
                json.dumps(candidate.value, ensure_ascii=False),
                candidate.source,
                float(candidate.confidence),
                int(candidate.priority),
                _iso(now),
                _iso(now),
                _iso(candidate.expires_at),
                supersedes,
            ),
        )
        return memory_id

    def write(
        self,
        *,
        scope: MemoryScope,
        candidate: MemoryCandidate,
        now: datetime | None = None,
    ) -> str:
        """Persiste un candidato que pase el Write Gate.

        Returns:
            `memory_id` generado.

        Raises:
            ValueError: Si el Write Gate rechaza el candidato (no se modifica la base).
        """
        decision = evaluate_write(candidate)
        if not decision.accepted:
            raise ValueError("Memory candidate rechazado: " + decision.reason)
        with self._connection() as conn:
            return self._insert_active(
                conn, scope=scope, candidate=candidate, supersedes=None, now=now or utc_now()
            )

    def list_scope(self, scope: MemoryScope, *, include_inactive: bool = False) -> list[dict[str, Any]]:
        """Lista los recuerdos del scope exacto (opcionalmente también los históricos)."""
        status_sql = "" if include_inactive else "AND status='active'"
        with self._connection() as conn:
            rows = conn.execute(
                f"""
                SELECT * FROM memory
                WHERE user_id=? AND project_id=? AND session_id=? {status_sql}
                ORDER BY updated_at DESC
                """,
                (scope.user_id, scope.project_id, scope.session_id),
            ).fetchall()
        return [self._row_to_dict(row) for row in rows]

    def retrieve(
        self,
        *,
        scope: MemoryScope,
        query: str | None = None,
        kinds: set[str] | None = None,
        limit: int = 4,
        now: datetime | None = None,
    ) -> list[dict[str, Any]]:
        """Retrieve Gate: recupera por scope, vigencia, tipo y relevancia léxica.

        El aislamiento se aplica antes del ranking; después se excluyen los recuerdos
        vencidos y, si hay query, se ordena por overlap + confianza + prioridad. Los
        empates favorecen la versión más reciente.
        """
        if limit < 0:
            raise ValueError("limit debe ser >= 0")
        now = now or utc_now()
        query_tokens = _tokens(query or "")
        ranked = []

        for item in self.list_scope(scope):
            expires_at = _parse_iso(item["expires_at"])
            if expires_at is not None and expires_at <= now:
                continue
            if kinds is not None and item["kind"] not in kinds:
                continue
            hay = _tokens(item["key"] + " " + json.dumps(item["value"], ensure_ascii=False))
            overlap = len(query_tokens & hay) / len(query_tokens) if query_tokens else 1.0
            if query_tokens and overlap == 0:
                continue
            score = overlap * 10 + float(item["confidence"]) + int(item["priority"]) * 0.1
            ranked.append({**item, "retrieve_score": round(score, 4)})

        ranked.sort(
            key=lambda item: (
                -item["retrieve_score"],
                -(_parse_iso(item["updated_at"]) or datetime.min.replace(tzinfo=timezone.utc)).timestamp(),
            )
        )
        return ranked[:limit]

    def supersede(
        self,
        old_memory_id: str,
        *,
        scope: MemoryScope,
        candidate: MemoryCandidate,
        now: datetime | None = None,
    ) -> str:
        """Reemplaza un recuerdo activo preservando la trazabilidad.

        La validación, el cambio de estado del anterior y la inserción del nuevo ocurren
        en una única transacción: si algo falla, no queda una preferencia "perdida".

        Raises:
            ValueError: Si el Write Gate rechaza el candidato.
            KeyError: Si el recuerdo anterior no está activo en ese scope.
        """
        decision = evaluate_write(candidate)
        if not decision.accepted:
            raise ValueError("Memory candidate rechazado: " + decision.reason)
        now = now or utc_now()
        with self._connection() as conn:
            old = conn.execute(
                """
                SELECT memory_id FROM memory
                WHERE memory_id=? AND user_id=? AND project_id=? AND session_id=? AND status='active'
                """,
                (old_memory_id, scope.user_id, scope.project_id, scope.session_id),
            ).fetchone()
            if old is None:
                raise KeyError("Recuerdo activo no encontrado en ese scope")
            conn.execute(
                "UPDATE memory SET status='superseded', updated_at=? WHERE memory_id=?",
                (_iso(now), old_memory_id),
            )
            return self._insert_active(
                conn, scope=scope, candidate=candidate, supersedes=old_memory_id, now=now
            )

    def delete(self, memory_id: str, *, scope: MemoryScope) -> None:
        """Soft delete: el recuerdo deja de recuperarse pero queda la trazabilidad."""
        with self._connection() as conn:
            conn.execute(
                """
                UPDATE memory SET status='deleted', updated_at=?
                WHERE memory_id=? AND user_id=? AND project_id=? AND session_id=?
                """,
                (_iso(utc_now()), memory_id, scope.user_id, scope.project_id, scope.session_id),
            )

    def purge_scope(self, scope: MemoryScope) -> int:
        """Borra definitivamente todos los recuerdos de un usuario y proyecto (privacidad).

        Returns:
            Cantidad de filas eliminadas.
        """
        with self._connection() as conn:
            cursor = conn.execute(
                "DELETE FROM memory WHERE user_id=? AND project_id=?",
                (scope.user_id, scope.project_id),
            )
            return cursor.rowcount
