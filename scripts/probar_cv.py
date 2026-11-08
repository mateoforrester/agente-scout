"""Prueba el onboarding con un CV: lee el archivo, oculta datos personales y extrae el perfil.

Uso (desde `scout/`):
    python scripts/probar_cv.py data/cvs/mi_cv.pdf

Necesita `USE_REAL_GEMINI=1` y `GEMINI_API_KEY` en el `.env`. Muestra qué tipos de datos
personales se ocultaron (cantidades, no valores), el perfil extraído y si encontró datos de
contacto, **sin imprimirlos**. No guarda nada en la memoria: el perfil es un borrador hasta
que el usuario lo confirma.
"""

from __future__ import annotations

import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from scout.config import ScoutSettings  # noqa: E402
from scout.llm.providers import build_provider, correr_async  # noqa: E402
from scout.onboarding import CVIlegibleError, extraer_perfil, leer_cv  # noqa: E402


def main(path: str) -> int:
    env = Path(__file__).resolve().parents[2] / ".env"
    settings = ScoutSettings.from_env(env if env.exists() else None)
    if not settings.use_real_gemini:
        print("Falta USE_REAL_GEMINI=1 en el .env para probar con Gemini.")
        return 1
    try:
        texto = leer_cv(path)
    except CVIlegibleError as exc:
        print(f"No se pudo leer el CV: {exc}")
        return 1

    provider = build_provider(settings)
    resultado = correr_async(extraer_perfil(provider, texto), provider)
    perfil = resultado.perfil
    print("Datos personales ocultados antes de mandar a Gemini:", resultado.datos_personales_ocultados or "ninguno")
    contacto = perfil.contacto.model_dump() if perfil.contacto else {}
    print("Contacto encontrado (no se muestra):", {k: bool(v) for k, v in contacto.items()} or "ninguno")
    print("\nPerfil extraído (borrador para confirmar):")
    print(json.dumps(perfil.para_prompt(), ensure_ascii=False, indent=2))
    for aviso in resultado.advertencias:
        print("Aviso:", aviso)
    print(f"\nTokens: {resultado.input_tokens} entrada / {resultado.output_tokens} salida")
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print(__doc__)
        sys.exit(2)
    sys.exit(main(sys.argv[1]))
