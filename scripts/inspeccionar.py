"""Muestra de forma legible qué está haciendo Scout: traza, state, memoria y contexto.

Uso (desde `scout/`):
    python scripts/inspeccionar.py              # todo, del último pedido
    python scripts/inspeccionar.py traza        # el log de eventos del último pedido
    python scripts/inspeccionar.py state        # el checkpoint (dónde quedó pausado)
    python scripts/inspeccionar.py memoria      # perfil y preferencias confirmados
    python scripts/inspeccionar.py contexto     # qué entró al contexto en la última decisión
    python scripts/inspeccionar.py traza run-xxxxxxxxxxxx   # un pedido puntual

Es lo mismo que muestra el panel "🔍 Qué está haciendo Scout" de la app (`scout/inspeccion.py`).
Solo lee; los datos de contacto no se muestran.
"""

from __future__ import annotations

import json
from pathlib import Path
import sys

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ / "src"))

from scout import inspeccion  # noqa: E402
from scout.agent import ScoutAgent  # noqa: E402
from scout.config import ScoutSettings  # noqa: E402
from scout.llm import FakeProvider  # noqa: E402
from scout.sources import FixtureSource  # noqa: E402

USUARIO = "local"  # el mismo usuario que usa la app


def main(que: str, run_id: str | None) -> None:
    settings = ScoutSettings(scout_data_dir=RAIZ / "data", scout_offline=True)
    # Solo para leer: proveedor y fuentes falsos, sin red ni API key.
    agente = ScoutAgent(settings, USUARIO, provider=FakeProvider(), sources=[FixtureSource()])
    try:
        run_id = run_id or inspeccion.ultimo_run(agente.repo, USUARIO)
        eventos = inspeccion.eventos_del_run(agente.traces, run_id) if run_id else []
        if que in ("traza", "todo") and run_id:
            print(f"=== TRAZA del pedido {run_id} ({len(eventos)} eventos) ===")
            for fila in inspeccion.traza_legible(eventos):
                print(f"  {fila['hora']} {fila['evento']:22} {fila['detalle']}")
        if que in ("state", "todo") and run_id:
            print(f"=== STATE del pedido {run_id} ===")
            estado = inspeccion.estado_legible(agente.estado(run_id),
                                               input_usd_per_million=settings.input_usd_per_million,
                                               output_usd_per_million=settings.output_usd_per_million)
            for clave, valor in estado.items():
                print(f"  {clave}: {json.dumps(valor, ensure_ascii=False) if isinstance(valor, (dict, list)) else valor}")
        if que in ("contexto", "todo") and eventos:
            contexto = inspeccion.contexto_del_ultimo_paso(eventos)
            if contexto:
                print(f"=== CONTEXTO del paso {contexto['paso']}: {contexto['usados']}/{contexto['presupuesto']} tokens ===")
                for seccion in contexto["secciones"]:
                    print(f"  {seccion['tokens']:5}  {seccion['sección']}" + ("  (recortada)" if seccion["recortada"] else ""))
                if contexto["descartadas"]:
                    print(f"  descartadas: {', '.join(contexto['descartadas'])}")
        if que in ("memoria", "todo"):
            print("=== MEMORIA (lo que confirmaste) ===")
            for fila in inspeccion.memoria_legible(agente.memory):
                print(f"  [{fila['estado']:10}] {fila['tipo']:10} {fila['clave']:20} origen={fila['origen']:18} "
                      f"vence={fila['vence']}  {fila['valor'][:180]}")
    finally:
        agente.close()


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "todo", sys.argv[2] if len(sys.argv) > 2 else None)
