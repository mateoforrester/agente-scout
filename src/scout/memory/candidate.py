"""Memoria durable del candidato: perfil y preferencias (C10).

Usa el `MemoryStore` (`store.py`). Todo lo que se persiste pasa por su Write Gate: solo
entra lo que el usuario confirmó (`confirmed=True`). El borrador que el LLM extrae del CV
nunca se guarda directamente (PARCIAL_2.md, sección 7).

Decisiones:
- Perfil: un único recuerdo `profile/perfil`; una nueva confirmación lo reemplaza con
  `supersede()`, preservando el historial.
- Preferencias: un recuerdo por campo, así cada uno tiene su propia procedencia
  (`user_form` o `user_feedback`), su TTL y su cadena de reemplazos.
- Namespace: `user_id` + `project_id="scout"`. El aislamiento lo aplica el store, no el
  modelo (C10 p20).
"""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Literal

from ..schemas import Perfil, Preferencias
from .store import MemoryCandidate, MemoryScope, MemoryStore, utc_now

PROJECT_ID = "scout"
PERFIL_KEY = "perfil"

FuentePreferencia = Literal["user_form", "user_feedback"]

# Datos que cambian con el tiempo: vencen y se vuelven a pedir (C10 p19).
TTL_PREFERENCIAS: dict[str, timedelta] = {
    "sueldo": timedelta(days=180),
    "modalidad": timedelta(days=180),
}

# El sueldo y su moneda se guardan juntos: separados podrían quedar inconsistentes.
_CAMPOS_PREFERENCIA = [
    "modalidad",
    "sueldo",
    "pais_residencia",
    "roles_buscados",
    "seniority_buscado",
    "sectores_evitar",
    "otras_restricciones",
]


def _preferencias_a_campos(prefs: Preferencias) -> dict[str, Any]:
    """Convierte `Preferencias` en los valores que se guardan, uno por clave."""
    data = prefs.model_dump(mode="json")
    monto = data.pop("sueldo_minimo")
    moneda = data.pop("moneda")
    data["sueldo"] = {"monto": monto, "moneda": moneda} if monto is not None else None
    return data


def _campos_a_preferencias(campos: dict[str, Any]) -> Preferencias:
    """Reconstruye `Preferencias` a partir de los recuerdos activos."""
    data = {key: value for key, value in campos.items() if key != "sueldo"}
    sueldo = campos.get("sueldo")
    if sueldo:
        data["sueldo_minimo"] = sueldo["monto"]
        data["moneda"] = sueldo["moneda"]
    return Preferencias.model_validate(data)


class CandidateMemory:
    """Perfil y preferencias persistentes de un candidato."""

    def __init__(self, path: str | Path, user_id: str):
        """Abre (o crea) la base de memoria para un usuario.

        Args:
            path: Ruta del SQLite del `MemoryStore`.
            user_id: Identidad confiable del usuario, construida por la aplicación.
        """
        self.store = MemoryStore(path)
        self.scope = MemoryScope(user_id=user_id, project_id=PROJECT_ID)

    # -- lectura ----------------------------------------------------------

    def _activos(self, kind: str) -> dict[str, dict]:
        """Recuerdos activos de un tipo, indexados por clave (incluye vencidos)."""
        return {
            item["key"]: item
            for item in self.store.list_scope(self.scope)
            if item["kind"] == kind
        }

    def _vigentes(self, kind: str, now: datetime | None) -> dict[str, Any]:
        """Valores activos y no vencidos de un tipo (Retrieve Gate: scope + TTL)."""
        return {
            item["key"]: item["value"]
            for item in self.store.retrieve(
                scope=self.scope, kinds={kind}, limit=1000, now=now
            )
        }

    def cargar_perfil(self) -> Perfil | None:
        """Devuelve el perfil confirmado, o `None` si todavía no hay onboarding."""
        vigentes = self._vigentes("profile", None)
        if PERFIL_KEY not in vigentes:
            return None
        return Perfil.model_validate(vigentes[PERFIL_KEY])

    def cargar_preferencias(self, *, now: datetime | None = None) -> Preferencias | None:
        """Devuelve las preferencias vigentes, o `None` si nunca se declararon.

        Los campos vencidos por TTL no se devuelven: quedan en su valor por defecto
        (sin restricción) hasta que el usuario los vuelva a confirmar.
        """
        if not self._activos("preference"):
            return None
        return _campos_a_preferencias(self._vigentes("preference", now))

    def campos_vencidos(self, *, now: datetime | None = None) -> list[str]:
        """Preferencias que existían pero vencieron: la UI las vuelve a pedir."""
        return sorted(set(self._activos("preference")) - set(self._vigentes("preference", now)))

    def historial(self) -> list[dict]:
        """Todos los recuerdos del scope, incluidos los reemplazados (trazabilidad)."""
        return self.store.list_scope(self.scope, include_inactive=True)

    # -- escritura --------------------------------------------------------

    def _escribir(
        self,
        *,
        kind: str,
        key: str,
        value: Any,
        source: str,
        expires_at: datetime | None,
        now: datetime | None,
    ) -> str | None:
        """Escribe un recuerdo confirmado; reemplaza el anterior si cambió.

        Returns:
            `memory_id` del recuerdo nuevo, o `None` si el valor no cambió.
        """
        anterior = self._activos(kind).get(key)
        if anterior is not None and anterior["value"] == value and anterior["source"] == source:
            vence = (
                datetime.fromisoformat(anterior["expires_at"])
                if anterior["expires_at"]
                else None
            )
            # Mismo valor y todavía vigente: no hay nada que escribir. Si venció, se
            # reescribe para renovar su TTL (el usuario lo volvió a confirmar).
            if vence is None or vence > (now or utc_now()):
                return None

        candidate = MemoryCandidate(
            kind=kind,
            key=key,
            value=value,
            source=source,
            confirmed=True,
            durable=True,
            confidence=1.0,
            expires_at=expires_at,
        )
        if anterior is None:
            return self.store.write(scope=self.scope, candidate=candidate, now=now)
        return self.store.supersede(
            anterior["memory_id"], scope=self.scope, candidate=candidate, now=now
        )

    def guardar_perfil(self, perfil: Perfil, *, now: datetime | None = None) -> str | None:
        """Persiste el perfil que el usuario confirmó en el formulario.

        Llamar solo después de la confirmación: es la única vía por la que un dato
        extraído del CV llega a la memoria durable.

        Returns:
            `memory_id` del perfil guardado, o `None` si no cambió.
        """
        return self._escribir(
            kind="profile",
            key=PERFIL_KEY,
            value=perfil.model_dump(mode="json"),
            source="user_confirmed_cv",
            expires_at=None,
            now=now,
        )

    def guardar_preferencias(
        self,
        prefs: Preferencias,
        *,
        source: FuentePreferencia = "user_form",
        now: datetime | None = None,
    ) -> list[str]:
        """Persiste todas las preferencias; solo reescribe los campos que cambiaron.

        Returns:
            Claves que se escribieron o reemplazaron.
        """
        now = now or utc_now()
        escritos = []
        for key, value in _preferencias_a_campos(prefs).items():
            ttl = TTL_PREFERENCIAS.get(key)
            memory_id = self._escribir(
                kind="preference",
                key=key,
                value=value,
                source=source,
                expires_at=now + ttl if ttl else None,
                now=now,
            )
            if memory_id is not None:
                escritos.append(key)
        return escritos

    def actualizar_preferencia(
        self,
        campo: str,
        valor: Any,
        *,
        source: FuentePreferencia = "user_feedback",
        now: datetime | None = None,
    ) -> str | None:
        """Cambia una sola preferencia confirmada por el usuario (ej. desde un feedback).

        El valor se valida reconstruyendo `Preferencias` completas antes de escribir,
        para no dejar la memoria en un estado inválido.

        Args:
            campo: Nombre del campo de `Preferencias` (o `sueldo`, con monto y moneda).
            valor: Nuevo valor confirmado.
            source: Procedencia del dato.

        Returns:
            `memory_id` escrito, o `None` si el valor no cambió.
        """
        if campo not in _CAMPOS_PREFERENCIA:
            raise ValueError(f"Preferencia desconocida: {campo}")
        now = now or utc_now()
        actuales = self._vigentes("preference", now)
        _campos_a_preferencias({**actuales, campo: valor})
        ttl = TTL_PREFERENCIAS.get(campo)
        return self._escribir(
            kind="preference",
            key=campo,
            value=valor,
            source=source,
            expires_at=now + ttl if ttl else None,
            now=now,
        )

    def borrar_todo(self, *, purgar: bool = False) -> int:
        """Borra el perfil y las preferencias del usuario (privacidad).

        Args:
            purgar: `False` hace soft delete, como enseña C10 (queda trazabilidad);
                `True` elimina las filas del usuario de forma definitiva.

        Returns:
            Cantidad de recuerdos afectados.
        """
        if purgar:
            return self.store.purge_scope(self.scope)
        activos = self.store.list_scope(self.scope)
        for item in activos:
            self.store.delete(item["memory_id"], scope=self.scope)
        return len(activos)
