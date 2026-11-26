"""Evidencia de la API: recorre el contrato HTTP y escribe `evals/resultados/api_report.json`.

Mismo patrón que `class14_report.json` del notebook de la Clase 14: el reporte registra lo
**observado** al ejecutar (códigos HTTP, versiones, eventos), no que algo funciona porque sus
archivos existan. Lo que este script no puede comprobar solo (Docker, Streamlit en el
navegador) queda como `"manual_pending"` y se completa con `--docker-verificado` (después de
seguir los pasos de Compose) y `--navegador-verificado` (después de probar la app a mano). Corre en modo demo, en una carpeta temporal: no usa tus datos ni
la red, y el reporte no guarda contenido del CV ni datos personales.

Uso (desde `scout/`):
    python scripts/reporte_api.py [--docker-verificado] [--navegador-verificado]
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import tempfile

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ / "src"))

from fastapi.testclient import TestClient  # noqa: E402

import re  # noqa: E402

from scout import api  # noqa: E402
from scout.agent import ScoutAgent  # noqa: E402
from scout.app_factory import AgenteArmado  # noqa: E402
from scout.config import ScoutSettings  # noqa: E402
from scout.demo import perfil_demo, proveedor_demo  # noqa: E402
from scout.schemas import Preferencias  # noqa: E402
from scout.servicio import ScoutService  # noqa: E402

SALIDA = RAIZ / "evals" / "resultados" / "api_report.json"


def _decision(run: dict, decision: str, **extra) -> dict:
    p = run["pendiente"]
    return {"decision": decision, "action_id": p["action_id"], "proposal_version": p["version"],
            "args_hash": p["args_hash"], **extra}


def ui_no_importa_agente() -> bool:
    """La interfaz es solo un cliente de la API: ningún archivo de `app/` importa `scout`."""
    return not any(re.search(r"^\s*(from|import)\s+scout\b", f.read_text(encoding="utf-8"), re.MULTILINE)
                   for f in (RAIZ / "app").glob("*.py"))


def main(docker_verificado: bool, navegador_verificado: bool = False) -> dict:
    with tempfile.TemporaryDirectory() as carpeta:
        agente = ScoutAgent(ScoutSettings(scout_data_dir=Path(carpeta), scout_offline=True), "local",
                            provider=proveedor_demo())
        agente.memory.guardar_perfil(perfil_demo())
        agente.memory.guardar_preferencias(Preferencias(pais_residencia="AR"))
        api.usar_servicio(ScoutService(armado=AgenteArmado(agente, False, False)))
        with TestClient(api.app) as client:
            conv = client.post("/conversaciones").json()["conv_id"]
            creado = client.post(f"/conversaciones/{conv}/pedidos", json={"texto": "buscame algo de atención al cliente"})
            run = creado.json()
            cv = client.post(f"/runs/{run['run_id']}/decisiones", json=_decision(run, "approve")).json()
            editado = client.post(f"/runs/{run['run_id']}/decisiones", json=_decision(
                cv, "edit", edited_args={"contenido": cv["pendiente"]["args"]["contenido"] + "\n\nDisponibilidad inmediata."})).json()
            vieja = client.post(f"/runs/{run['run_id']}/decisiones", json=_decision(cv, "approve"))
            final = client.post(f"/runs/{run['run_id']}/decisiones", json=_decision(editado, "approve")).json()
            eventos = client.get(f"/runs/{run['run_id']}/eventos").json()
            replay = client.get(f"/runs/{run['run_id']}/eventos/stream").text
            with client.stream("POST", f"/conversaciones/{conv}/pedidos/stream",
                               json={"texto": "buscame algo de atención al cliente"}) as vivo:
                texto_vivo = "".join(vivo.iter_text())
            pruebas = {
                "health_live": client.get("/health/live").status_code == 200,
                "health_ready": client.get("/health/ready").status_code == 200,
                "crear_run_201": creado.status_code == 201,
                "leer_run_200": client.get(f"/runs/{run['run_id']}").status_code == 200,
                "validacion_422": client.post(f"/conversaciones/{conv}/pedidos", json={"texto": ""}).status_code == 422,
                "inexistente_404": client.get("/runs/no-existe").status_code == 404,
                "aprobacion_vieja_409": vieja.status_code == 409,
                "edicion_versionada": editado["pendiente"]["version"] == cv["pendiente"]["version"] + 1,
                "cv_guardado_tras_aprobar": final["estado"] == "terminado",
                "eventos_json_igual_sse": bool(eventos) and replay.count("data: ") == len(eventos),
                "progreso_en_vivo": texto_vivo.count("event: progreso") > 0 and "event: pausado" in texto_vivo,
                "perfil_sin_contacto": "example.com" not in json.dumps(client.get("/perfil").json()),
                "cv_pdf": client.get(f"/cvs/{cv['pendiente']['args']['vacante_id']}/pdf").content.startswith(b"%PDF"),
                "inspeccion": bool(client.get(f"/conversaciones/{conv}/inspeccion").json()["traza"]),
                "mensajes_con_pausa_activa": any(m["activo"] for m in client.get(f"/conversaciones/{conv}/mensajes").json()),
                "borrar_todo_exige_confirmar": client.delete("/datos").status_code == 422,
                "swagger_con_respuestas": "409" in api.app.openapi()["paths"]["/runs/{run_id}/decisiones"]["post"]["responses"],
            }
            endpoints = sorted(f"{metodo.upper()} {ruta}" for ruta, ops in api.app.openapi()["paths"].items()
                               for metodo in ops)
        api.usar_servicio(None)

    reporte = {
        "proyecto": "scout",
        "etapa": "api_y_despliegue",
        "generado_utc": datetime.now(timezone.utc).isoformat(),
        "modo": "demo (LLM simulado, vacantes ficticias)",
        "arquitectura": {"transporte": "FastAPI", "servicio": "ScoutService", "dominio": "ScoutAgent + LangGraph",
                         "ui": "Streamlit, cliente HTTP de la API (no importa el agente)",
                         "ui_no_importa_el_agente": ui_no_importa_agente(),
                         "checkpointer": "SqliteSaver"},
        "api": {"endpoints": endpoints, "pruebas": pruebas, "codigos_observados": [200, 201, 404, 409, 422]},
        "hitl": {"version_inicial": cv["pendiente"]["version"], "version_editada": editado["pendiente"]["version"],
                 "aprobacion_vieja_rechazada": vieja.status_code == 409, "estado_final": final["estado"]},
        "eventos": {"json": len(eventos), "replay_sse": replay.count("data: "),
                    "en_vivo": "SSE con progreso durante la ejecución (/pedidos/stream, /decisiones/stream)"},
        "despliegue": {
            "docker_compose": "verificado" if docker_verificado else "manual_pending",
            # El navegador lo prueba una persona (clicks reales): no se marca solo.
            "streamlit_navegador": "verificado" if navegador_verificado else "manual_pending",
            "limites": ["sin autenticación (solo 127.0.0.1)", "un solo worker (SQLite)",
                        "sin cola de background"],
        },
        "definition_of_done": {"pruebas_api": all(pruebas.values()), "ui_cliente_http": ui_no_importa_agente()},
    }
    SALIDA.parent.mkdir(parents=True, exist_ok=True)
    SALIDA.write_text(json.dumps(reporte, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return reporte


if __name__ == "__main__":
    resultado = main("--docker-verificado" in sys.argv, "--navegador-verificado" in sys.argv)
    ok = sum(resultado["api"]["pruebas"].values())
    print(f"✓ {SALIDA.relative_to(RAIZ)}: {ok}/{len(resultado['api']['pruebas'])} pruebas de la API")
    for nombre, valor in resultado["api"]["pruebas"].items():
        print(f"  {'✓' if valor else '✗'} {nombre}")
    print(f"  docker: {resultado['despliegue']['docker_compose']} · navegador: "
          f"{resultado['despliegue']['streamlit_navegador']}")
