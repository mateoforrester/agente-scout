"""Carga de skills en formato Agent Skill (carpeta con `SKILL.md` + `references/`).

Basado en `SkillLoader` de la Clase 10, con *progressive disclosure*: primero solo el
frontmatter, después el cuerpo de la skill elegida y recién cuando hace falta cada
recurso (C10 p10-11). Cada lectura queda registrada para poder explicar qué skill y qué
versión se usó (C10 p11).

Cómo se usa en Scout (C10 p5-8, p22):
- La skill **orienta al agente**: en la preparación se elige una por el pedido del usuario
  (`choose`, el selector léxico explicable de la clase) y su cuerpo entra al contexto del
  agente. El agente usa las tools; la skill no ejecuta nada.
- Las tools leen recursos de la skill como datos (`load_resource`): `evaluar_fit` la rúbrica
  de `busqueda-laboral`, `adaptar_cv` las reglas y el checklist de `adaptacion-cv`.
- La skill no da permisos: la autorización sigue en `ToolRegistry`/`ToolPolicy` (C10 p8).

Adaptado a Scout:
- La metadata usa claves sin el prefijo `course-` del curso (`version`, `activation`,
  `negative-signals`, `tool-hints`, `resources`, `tags`).
- La comparación ignora tildes además de mayúsculas ("búscame" = "buscame").
- Los eventos no se acumulan: el grafo los vacía con `drain_events()` y los escribe en la
  traza del run.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
import unicodedata
from typing import Any

import yaml

_SKILL_NAME = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


def _normalize(text: str) -> str:
    """Minúsculas, sin tildes y con espacios simples."""
    sin_tildes = "".join(
        c for c in unicodedata.normalize("NFD", str(text)) if unicodedata.category(c) != "Mn"
    )
    return " ".join(sin_tildes.casefold().split())


def _split_metadata(value: Any) -> list[str]:
    """Las listas en la metadata se escriben como texto separado por `|`."""
    return [item.strip() for item in str(value or "").split("|") if item.strip()]


@dataclass(frozen=True)
class SkillSelection:
    """Resultado explicable de elegir una skill (C10 p11)."""

    selected: str | None
    reason: str
    candidates: list[dict[str, Any]]


class SkillLoader:
    """Descubre y carga skills desde un directorio raíz."""

    def __init__(self, root: str | Path):
        """Args:
            root: Carpeta que contiene una subcarpeta por skill.
        """
        self.root = Path(root)
        self.events: list[dict[str, Any]] = []

    def _skill_path(self, name: str) -> Path:
        """Ruta del `SKILL.md`, sin permitir salir de la raíz."""
        directory = (self.root / name).resolve()
        if directory.parent != self.root.resolve():
            raise ValueError("La skill debe ser una carpeta directa de la raíz")
        return directory / "SKILL.md"

    @staticmethod
    def _validate_frontmatter(path: Path, frontmatter: dict) -> None:
        """Valida el frontmatter según el formato Agent Skills."""
        name = frontmatter.get("name")
        description = frontmatter.get("description")
        if not isinstance(name, str) or not _SKILL_NAME.fullmatch(name):
            raise ValueError(f"Nombre de skill inválido: {name!r}")
        if name != path.parent.name:
            raise ValueError("El name del frontmatter debe coincidir con la carpeta")
        if not isinstance(description, str) or not (1 <= len(description) <= 1024):
            raise ValueError("description debe tener entre 1 y 1024 caracteres")
        metadata = frontmatter.get("metadata", {})
        if metadata is not None and not isinstance(metadata, dict):
            raise ValueError("metadata debe ser un mapping")
        for key, value in (metadata or {}).items():
            if not isinstance(key, str) or not isinstance(value, str):
                raise ValueError("La metadata de una skill es string → string")

    def _read_frontmatter(self, path: Path) -> dict:
        """Lee solo el frontmatter, sin consumir el cuerpo (nivel 1)."""
        lines = []
        with path.open("r", encoding="utf-8") as handle:
            if handle.readline().strip() != "---":
                raise ValueError(f"{path} no comienza con frontmatter")
            for line in handle:
                if line.strip() == "---":
                    break
                lines.append(line)
            else:
                raise ValueError(f"{path} no cierra el frontmatter")

        frontmatter = yaml.safe_load("".join(lines)) or {}
        self._validate_frontmatter(path, frontmatter)
        self.events.append({
            "event": "metadata_read",
            "skill": frontmatter["name"],
            "version": str((frontmatter.get("metadata") or {}).get("version", "sin_version")),
        })
        return frontmatter

    @staticmethod
    def _entry(frontmatter: dict) -> dict:
        """Resumen de la skill a partir de su frontmatter."""
        metadata = frontmatter.get("metadata") or {}
        return {
            "name": frontmatter["name"],
            "description": frontmatter["description"],
            "version": str(metadata.get("version", "sin_version")),
            "activation": {
                "when": _split_metadata(metadata.get("activation")),
                "when_not": _split_metadata(metadata.get("negative-signals")),
            },
            "tool_hints": _split_metadata(metadata.get("tool-hints")),
            "resources": _split_metadata(metadata.get("resources")),
            "tags": _split_metadata(metadata.get("tags")),
        }

    def list_summaries(self) -> list[dict]:
        """Lista todas las skills leyendo solo su frontmatter."""
        return [self._entry(self._read_frontmatter(path)) for path in sorted(self.root.glob("*/SKILL.md"))]

    @staticmethod
    def _score(query: str, entry: dict) -> tuple[int, list[str], list[str]]:
        """Selector léxico explicable de la clase: +2 por señal positiva, -3 por negativa, +1 por tag."""
        text = _normalize(query)
        positive = [_normalize(item) for item in entry["activation"]["when"]]
        negative = [_normalize(item) for item in entry["activation"]["when_not"]]
        matched_positive = [item for item in positive if item and item in text]
        matched_negative = [item for item in negative if item and item in text]
        score = 2 * len(matched_positive) - 3 * len(matched_negative)
        score += sum(1 for tag in entry["tags"] if _normalize(tag) in text)
        return score, matched_positive, matched_negative

    def shortlist(self, query: str, limit: int = 3) -> list[dict]:
        """Skills con puntaje positivo para el pedido, de mayor a menor."""
        if limit < 0:
            raise ValueError("limit debe ser >= 0")
        rows = []
        for entry in self.list_summaries():
            score, pos, neg = self._score(query, entry)
            if score > 0:
                rows.append({
                    "name": entry["name"],
                    "version": entry["version"],
                    "description": entry["description"],
                    "score": score,
                    "matched_positive": pos,
                    "matched_negative": neg,
                })
        rows.sort(key=lambda item: (-item["score"], item["name"]))
        return rows[:limit]

    def choose(self, query: str, *, min_score: int = 2, ambiguity_margin: int = 0) -> SkillSelection:
        """Elige una skill o devuelve un fallback explícito (sin candidatas, baja confianza o empate)."""
        candidates = self.shortlist(query)
        if not candidates:
            return SkillSelection(selected=None, reason="fallback:no_candidate", candidates=[])
        top = candidates[0]
        if top["score"] < min_score:
            return SkillSelection(selected=None, reason="fallback:low_confidence", candidates=candidates)
        if len(candidates) > 1 and top["score"] - candidates[1]["score"] <= ambiguity_margin:
            return SkillSelection(selected=None, reason="fallback:ambiguous", candidates=candidates)
        return SkillSelection(selected=top["name"], reason="selected", candidates=candidates)

    def version(self, name: str) -> str:
        """Versión de una skill leyendo solo su frontmatter (para registrar qué se usó)."""
        return self._entry(self._read_frontmatter(self._skill_path(name)))["version"]

    def drain_events(self) -> list[dict[str, Any]]:
        """Devuelve los eventos registrados desde la última vez y los borra."""
        events, self.events = self.events, []
        return events

    def load(self, name: str) -> dict:
        """Carga el frontmatter más el cuerpo completo del `SKILL.md` (nivel 2).

        Returns:
            Resumen de la skill + `instructions` con el cuerpo en Markdown.
        """
        path = self._skill_path(name)
        frontmatter = self._read_frontmatter(path)
        entry = self._entry(frontmatter)
        _, _, body = path.read_text(encoding="utf-8").split("---", 2)
        body = body.strip()
        if not body:
            raise ValueError("SKILL.md debe contener instrucciones")
        self.events.append({"event": "skill_body_load", "skill": name, "version": entry["version"]})
        return {**entry, "frontmatter": frontmatter, "instructions": body}

    def load_resource(self, name: str, relative_path: str) -> str:
        """Carga un recurso de la skill (nivel 3) sin permitir salir de su carpeta."""
        directory = self._skill_path(name).parent
        resource = (directory / relative_path).resolve()
        if resource != directory and directory not in resource.parents:
            raise ValueError("Ruta de recurso fuera de la skill")
        if not resource.is_file():
            raise FileNotFoundError(relative_path)
        self.events.append({"event": "resource_load", "skill": name, "resource": relative_path})
        return resource.read_text(encoding="utf-8")
