"""Armado del agente según la configuración, compartido por la interfaz y la API.

La app de Streamlit y la API (C14) tienen que usar **el mismo agente con las mismas reglas**:
si cada una eligiera su modo por su cuenta, podrían ver cosas distintas. Esta fábrica decide
una sola vez:

- Gemini real (`USE_REAL_GEMINI=1` + key) → agente real; vacantes reales salvo que
  `SCOUT_OFFLINE` se haya fijado a propósito.
- Sin key → **modo demo**: LLM simulado (`demo.py`) y vacantes ficticias.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .agent import ScoutAgent
from .config import ScoutSettings
from .demo import proveedor_demo

RAIZ = Path(__file__).resolve().parents[2]


def cargar_settings() -> ScoutSettings:
    """Lee el `.env` de `scout/` o, si no hay, el de la carpeta de arriba (el del curso)."""
    for env in (RAIZ / ".env", RAIZ.parent / ".env"):
        if env.exists():
            return ScoutSettings.from_env(env)
    return ScoutSettings()


@dataclass
class AgenteArmado:
    agente: ScoutAgent
    modo_vivo: bool  # ¿Gemini real?
    vacantes_reales: bool  # ¿Get on Board / Himalayas o vacantes de ejemplo?

    @property
    def modo(self) -> str:
        if self.modo_vivo:
            return "real" if self.vacantes_reales else "real_con_vacantes_de_ejemplo"
        return "demo"


def crear_agente(settings: ScoutSettings | None = None) -> AgenteArmado:
    """Crea el agente del usuario configurado (`SCOUT_USER_ID`, por defecto "local")."""
    settings = settings or cargar_settings()
    if settings.use_real_gemini:
        # Con Gemini real se buscan vacantes reales, salvo que SCOUT_OFFLINE se haya fijado a propósito.
        if "scout_offline" not in settings.model_fields_set:
            settings = settings.model_copy(update={"scout_offline": False})
        return AgenteArmado(ScoutAgent(settings, settings.scout_user_id), True, not settings.scout_offline)
    demo = settings.model_copy(update={"scout_offline": True})
    return AgenteArmado(ScoutAgent(demo, demo.scout_user_id, provider=proveedor_demo()), False, False)
