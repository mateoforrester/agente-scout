"""Configuración validada de Scout.

Basada en `Settings` de la Clase 3 (pydantic-settings + `SecretStr`, modo seguro por
defecto, validación del modo vivo) y extendida con lo propio de Scout: rutas de datos,
fuentes de vacantes y límites del agente (PARCIAL_2.md, sección 10).
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Carpeta `scout/` (la raíz del proyecto).
RAIZ_PROYECTO = Path(__file__).resolve().parents[2]


class ScoutSettings(BaseSettings):
    """Configuración de la aplicación, leída de variables de entorno o de un `.env`."""

    model_config = SettingsConfigDict(
        extra="ignore",
        case_sensitive=False,
        env_file_encoding="utf-8",
    )

    # -- Modelo (C3) ------------------------------------------------------
    app_env: Literal["development", "testing", "production"] = "development"
    gemini_api_key: SecretStr | None = None
    # Modo seguro: sin llamadas reales hasta que se habilite explícitamente.
    use_real_gemini: bool = False
    default_model: str = "gemini-3.1-flash-lite"
    # Routing de modelo (C4 p14-15): el CV es una sola generación por vacante y donde más
    # importa la calidad de redacción; se puede usar un modelo más fuerte solo ahí. Vacío =
    # el mismo modelo que el resto (liviano y barato para evaluar en lote).
    cv_model: str | None = None

    request_timeout_seconds: float = Field(default=20.0, gt=0)
    max_retries: int = Field(default=2, ge=0, le=8)
    retry_base_delay_seconds: float = Field(default=0.25, ge=0)
    max_concurrency: int = Field(default=3, ge=1, le=32)

    # Precios para estimar costo por run (tokenomics, C1).
    input_usd_per_million: float = Field(default=0.25, ge=0)
    output_usd_per_million: float = Field(default=1.50, ge=0)

    # -- Datos y fuentes --------------------------------------------------
    scout_data_dir: Path = Path("data")
    # Scout es de un solo usuario y sin autenticación (como el laboratorio de C14, p30); la
    # memoria igual va con namespace por usuario (C10 p20).
    scout_user_id: str = Field(default="local", min_length=1)
    scout_offline: bool = True
    scout_enable_remotive: bool = False
    adzuna_app_id: str | None = None
    adzuna_app_key: SecretStr | None = None

    # -- Límites del agente: "un agente no es un while True" (C9 p15) -----
    scout_max_steps: int = Field(default=12, ge=1, le=50)
    scout_max_tool_calls: int = Field(default=20, ge=1, le=100)
    scout_max_analisis_profundos: int = Field(default=3, ge=0, le=10)
    # Tiempo de un pedido, sin contar lo que el usuario tarda en aprobar (cada pausa HITL
    # reinicia el reloj). Alcanza para buscar (40 s) + evaluar (90 s) + analizar (45 s)
    # + adaptar el CV (150 s) con margen; cada tool corta sola antes de su propio timeout.
    scout_run_timeout_seconds: float = Field(default=300.0, gt=0)
    scout_max_vueltas_revisor: int = Field(default=2, ge=0, le=5)
    # Tope de costo estimado por pedido (C9 p15: "pasos, llamadas, tokens, tiempo o costo").
    # Un pedido completo medido con Gemini Flash Lite (buscar, evaluar 10, proponer, generar
    # y guardar el CV) costó ~USD 0,03 (67.000 tokens de entrada).
    scout_max_costo_usd_por_run: float = Field(default=0.10, gt=0)

    @model_validator(mode="after")
    def _anclar_datos(self) -> "ScoutSettings":
        """Una ruta relativa (`data`) es relativa al proyecto, no a la carpeta desde donde se corre.

        Si no, levantar la API desde otra carpeta usaría otra base y el perfil "desaparecería".
        """
        if not self.scout_data_dir.is_absolute():
            self.scout_data_dir = RAIZ_PROYECTO / self.scout_data_dir
        return self

    @model_validator(mode="after")
    def _validar_modo_vivo(self) -> "ScoutSettings":
        """La app falla al iniciar si se pide Gemini real sin key (C3: fail fast)."""
        if self.use_real_gemini and self.gemini_api_key is None:
            raise ValueError("USE_REAL_GEMINI=1 requiere GEMINI_API_KEY")
        return self

    @classmethod
    def from_env(cls, env_path: str | Path | None = None) -> "ScoutSettings":
        """Carga la configuración, usando un `.env` si existe."""
        path = Path(env_path) if env_path is not None else None
        values = {"_env_file": path} if path is not None and path.exists() else {}
        return cls(**values)

    def api_key_value(self) -> str | None:
        """Devuelve la API key de Gemini en texto plano, solo para crear el cliente."""
        return self.gemini_api_key.get_secret_value() if self.gemini_api_key else None

    @property
    def modelo_cv(self) -> str:
        """Modelo para generar y revisar el CV adaptado."""
        return self.cv_model or self.default_model

    @property
    def adzuna_enabled(self) -> bool:
        """Adzuna es opcional: se activa solo con app_id y app_key configurados."""
        return bool(self.adzuna_app_id) and self.adzuna_app_key is not None

    @property
    def memory_db_path(self) -> Path:
        """SQLite del `MemoryStore` (perfil y preferencias, C10)."""
        return self.scout_data_dir / "memory.sqlite"

    @property
    def vacancy_db_path(self) -> Path:
        """SQLite del repo de vacantes, evaluaciones y feedback."""
        return self.scout_data_dir / "vacancies.sqlite"

    @property
    def checkpoint_db_path(self) -> Path:
        """SQLite del checkpointer de LangGraph (C11)."""
        return self.scout_data_dir / "checkpoints.sqlite"

    @property
    def trace_path(self) -> Path:
        """JSONL de trazas (C3)."""
        return self.scout_data_dir / "traces.jsonl"

    def safe_dict(self) -> dict:
        """Configuración apta para logs: los secretos quedan enmascarados."""
        data = self.model_dump(exclude={"gemini_api_key", "adzuna_app_key"})
        data["gemini_api_key"] = "***configurada***" if self.gemini_api_key else None
        data["adzuna_app_key"] = "***configurada***" if self.adzuna_app_key else None
        return data
