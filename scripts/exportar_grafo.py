"""Exporta la arquitectura a `docs/arquitectura.md`: capas, grafo de LangGraph y endpoints.

Nada se dibuja a mano: el grafo sale del grafo compilado (`get_graph().draw_mermaid()`) y la
tabla de endpoints, del contrato OpenAPI de la API (`app.openapi()`). Así coincide siempre con la
implementación (lo pide la consigna). Se arma en modo offline, sin API key ni red.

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

ENCABEZADO = """# Arquitectura de Scout

> Generado por `scripts/exportar_grafo.py` a partir del código (grafo compilado y contrato
> OpenAPI). No editar a mano: si cambia algo, se vuelve a correr el script.

## Capas (C14 p5)

```mermaid
graph LR;
    navegador([Persona en el navegador]) --> ui[Streamlit<br/>app/streamlit_app.py]
    otro([Swagger / otro programa]) --> api
    ui -- HTTP --> api[FastAPI<br/>src/scout/api.py]
    api --> servicio[Servicio de aplicación<br/>src/scout/servicio.py]
    servicio --> agente[Agente: LangGraph + tools + skills<br/>src/scout/agent/]
    agente --> datos[(SQLite + trazas<br/>memoria, checkpoints, repo)]
    agente --> gemini([Gemini])
    agente --> fuentes([Get on Board / Himalayas])
```

La interfaz no importa el agente: le habla a la API por HTTP. En Docker, `ui` llama a
`http://api:8000` y solo `api` monta el volumen de datos.

## Grafo del agente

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


def endpoints() -> str:
    """Tabla de endpoints desde el contrato OpenAPI de la API."""
    from scout.api import app

    filas = ["| Método | Ruta | Qué hace | Respuestas |", "|---|---|---|---|"]
    for ruta, operaciones in app.openapi()["paths"].items():
        for metodo, op in operaciones.items():
            resumen = (op.get("description") or op.get("summary") or "").split("\n")[0]
            codigos = ", ".join(sorted(op.get("responses", {})))
            filas.append(f"| {metodo.upper()} | `{ruta}` | {resumen} | {codigos} |")
    return "\n".join(filas)


def main() -> None:
    SALIDA.write_text(f"{ENCABEZADO}```mermaid\n{mermaid().strip()}\n```\n\n"
                      f"## Endpoints de la API (desde `/openapi.json`)\n\n{endpoints()}\n", encoding="utf-8")
    print(f"Diagrama exportado en {SALIDA}")


if __name__ == "__main__":
    main()
