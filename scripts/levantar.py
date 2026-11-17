"""Levanta Scout local con un solo comando: la API (FastAPI) y la interfaz (Streamlit).

Es lo mismo que las dos terminales del notebook de la Clase 14 (Uvicorn en una, Streamlit en
otra), pero juntas, para la demo:

    python scripts/levantar.py                 # desde scout/

- La API usa el puerto 8000 y la interfaz el 8501; si alguno está ocupado (por ejemplo, por
  otro proyecto), usa el siguiente libre y le pasa la URL de la API a la interfaz
  (`SCOUT_API_URL`), así nunca le habla a una API que no es Scout.
- Espera a que la API esté lista (`/health/ready`) antes de abrir la interfaz.
- Ctrl+C apaga las dos.
"""

from __future__ import annotations

import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import time
import urllib.request

RAIZ = Path(__file__).resolve().parents[1]


def puerto_libre(desde: int) -> int:
    for puerto in range(desde, desde + 50):
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", puerto)) != 0:
                return puerto
    raise RuntimeError(f"No hay puertos libres desde el {desde}")


def esperar_api(url: str, segundos: float = 60) -> bool:
    limite = time.time() + segundos
    while time.time() < limite:
        try:
            with urllib.request.urlopen(f"{url}/health/ready", timeout=2) as respuesta:
                if b'"servicio":"scout"' in respuesta.read().replace(b" ", b""):
                    return True
        except OSError:
            pass
        time.sleep(0.5)
    return False


def _apagar_con_senal(_signum, _frame) -> None:
    # `kill` / cerrar la terminal: se apaga igual que con Ctrl+C (sin dejar procesos huérfanos).
    raise KeyboardInterrupt


def main() -> int:
    signal.signal(signal.SIGTERM, _apagar_con_senal)
    if hasattr(signal, "SIGHUP"):
        signal.signal(signal.SIGHUP, _apagar_con_senal)
    puerto_api, puerto_ui = puerto_libre(8000), puerto_libre(8501)
    url_api = f"http://127.0.0.1:{puerto_api}"
    entorno = {**os.environ, "SCOUT_API_URL": url_api}
    api = subprocess.Popen([sys.executable, "-m", "uvicorn", "scout.api:app", "--app-dir", "src",
                            "--host", "127.0.0.1", "--port", str(puerto_api)], cwd=RAIZ, env=entorno)
    ui = None
    try:
        if not esperar_api(url_api):
            print("La API no quedó lista: revisá los mensajes de arriba.", flush=True)
            return 1
        ui = subprocess.Popen([sys.executable, "-m", "streamlit", "run", "app/streamlit_app.py",
                               # Solo desde esta computadora: la app no tiene autenticación.
                               "--server.address", "127.0.0.1",
                               "--server.port", str(puerto_ui), "--server.headless", "true",
                               "--browser.gatherUsageStats", "false"], cwd=RAIZ, env=entorno)
        print(f"\n  Scout listo:\n    App:     http://localhost:{puerto_ui}\n"
              f"    API:     {url_api}  (Swagger: {url_api}/docs)\n  Ctrl+C para apagar.\n", flush=True)
        while api.poll() is None and ui.poll() is None:
            time.sleep(0.5)
        return 1
    except KeyboardInterrupt:
        return 0
    finally:
        for proceso in (ui, api):
            if proceso is not None and proceso.poll() is None:
                proceso.terminate()
                try:
                    proceso.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    proceso.kill()


if __name__ == "__main__":
    sys.exit(main())
