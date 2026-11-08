"""Exporta el diagrama del grafo de LangGraph a `docs/arquitectura.md`.

El diagrama sale del grafo compilado (`get_graph().draw_mermaid()`), no se dibuja a mano:
así coincide siempre con la implementación. Se arma en modo offline, sin API key ni red.

Uso (desde `scout/`):
    python scripts/exportar_grafo.py
"""

from __future__ import annotations

from pathlib import Path
import sys
import tempfile

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ / "src"))

from scout.agent import ScoutAgent  # noqa: E402
from scout.config import ScoutSettings  # noqa: E402
from scout.llm import FakeProvider  # noqa: E402
from scout.sources import FixtureSource  # noqa: E402
from scout.sources.detalle import FixtureDetalleFetcher  # noqa: E402

SALIDA = RAIZ / "docs" / "arquitectura.md"

ENCABEZADO = """# Arquitectura: grafo del agente

> Generado por `scripts/exportar_grafo.py` a partir del grafo compilado. No editar a mano:
> si cambia el grafo, se vuelve a correr el script.

Etapas de C10 (preparación → ejecución → persistencia) envolviendo el Agent Loop de C9
(`decidir` ⇄ `ejecutar_tool`) y los dos puntos de aprobación humana de C11:
`aprobar_intencion` (¿adapto el CV para esta vacante?) y `revisar_cv` (aceptar, editar o
descartar el CV generado). Las flechas punteadas son rutas condicionales.

"""


def mermaid() -> str:
    """Diagrama Mermaid del grafo, construido con dependencias offline."""
    with tempfile.TemporaryDirectory() as carpeta:
        settings = ScoutSettings(scout_data_dir=Path(carpeta), scout_offline=True, use_real_gemini=False)
        agente = ScoutAgent(settings, "export", provider=FakeProvider(), sources=[FixtureSource()],
                            fetcher=FixtureDetalleFetcher())
        try:
            return agente.graph.get_graph().draw_mermaid()
        finally:
            agente.close()


def main() -> None:
    SALIDA.write_text(f"{ENCABEZADO}```mermaid\n{mermaid().strip()}\n```\n", encoding="utf-8")
    print(f"Diagrama exportado en {SALIDA}")


if __name__ == "__main__":
    main()
