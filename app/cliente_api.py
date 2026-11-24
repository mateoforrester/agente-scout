"""Cliente HTTP de la API de Scout: el único punto de contacto entre la pantalla y el agente.

Como `call_api(...)` de la app del notebook de la Clase 14: la interfaz **no importa el agente**,
no lee las bases ni los checkpoints; hace requests a FastAPI (C14 p5, p24-25). Por eso este
archivo no importa nada de `scout`.

- `SCOUT_API_URL` (por defecto `http://localhost:8000`), como `C14_API_URL` del curso.
- Los errores de la API llegan como `ApiError` con el código y un mensaje legible.
- `en_vivo` lee el SSE de las rutas `/stream` y avisa cada paso mientras el agente trabaja.
"""

from __future__ import annotations

import json
import os
from typing import Any, Callable

import httpx

URL_POR_DEFECTO = "http://localhost:8000"
# Versión de la API con la que esta pantalla sabe hablar.
VERSION_COMPATIBLE = "1.1"
# Un pedido puede tardar hasta 300 s (SCOUT_RUN_TIMEOUT_SECONDS): el stream espera un poco más.
TIMEOUT_NORMAL_S = 30.0
TIMEOUT_EN_VIVO_S = 330.0


class ApiError(Exception):
    """La API respondió con un error (4xx/5xx)."""

    def __init__(self, status: int, detalle: str):
        super().__init__(detalle)
        self.status = status
        self.detalle = detalle


class ApiCaidaError(Exception):
    """No hay ninguna API escuchando en esa URL."""


def _detalle(respuesta: httpx.Response) -> str:
    try:
        detalle = respuesta.json().get("detail")
    except ValueError:
        return respuesta.text[:300] or f"HTTP {respuesta.status_code}"
    if isinstance(detalle, list):  # 422 de FastAPI: lista de errores de validación
        return "; ".join(str(e.get("msg", e)) for e in detalle)
    return str(detalle)


class ClienteScout:
    def __init__(self, base_url: str | None = None):
        self.base_url = (base_url or os.getenv("SCOUT_API_URL") or URL_POR_DEFECTO).rstrip("/")
        self._http = httpx.Client(base_url=self.base_url, timeout=TIMEOUT_NORMAL_S)

    def _pedir(self, metodo: str, ruta: str, **kwargs: Any) -> httpx.Response:
        try:
            respuesta = self._http.request(metodo, ruta, **kwargs)
        except httpx.TransportError as exc:
            raise ApiCaidaError(f"No hay una API de Scout en {self.base_url}") from exc
        if respuesta.status_code >= 400:
            raise ApiError(respuesta.status_code, _detalle(respuesta))
        return respuesta

    def get(self, ruta: str, **params: Any) -> Any:
        return self._pedir("GET", ruta, params=params or None).json()

    def post(self, ruta: str, json_: dict | None = None, **kwargs: Any) -> Any:
        respuesta = self._pedir("POST", ruta, json=json_, **kwargs)
        return respuesta.json() if respuesta.content else None

    def delete(self, ruta: str, **params: Any) -> None:
        self._pedir("DELETE", ruta, params=params or None)

    def descargar(self, ruta: str) -> bytes:
        return self._pedir("GET", ruta).content

    def verificar(self) -> dict:
        """Confirma que del otro lado está Scout, listo y en una versión compatible."""
        try:
            listo = self.get("/health/ready")
        except ApiError as exc:
            if exc.status == 503:
                raise
            raise ApiError(exc.status, f"En {self.base_url} hay otra API, no Scout") from exc
        if listo.get("servicio") != "scout":
            raise ApiError(0, f"En {self.base_url} hay otra API, no Scout")
        if listo.get("version") != VERSION_COMPATIBLE:
            raise ApiError(0, f"La API de Scout es la versión {listo.get('version')} y esta pantalla espera la "
                              f"{VERSION_COMPATIBLE}: reiniciá las dos")
        return listo

    def en_vivo(self, ruta: str, json_: dict, al_progresar: Callable[[dict], None]) -> dict:
        """POST a una ruta `/stream`: avisa cada evento y devuelve el estado final del pedido."""
        try:
            with self._http.stream("POST", ruta, json=json_, timeout=TIMEOUT_EN_VIVO_S) as respuesta:
                if respuesta.status_code >= 400:
                    respuesta.read()
                    raise ApiError(respuesta.status_code, _detalle(respuesta))
                evento, final = None, None
                for linea in respuesta.iter_lines():
                    if linea.startswith("event: "):
                        evento = linea[7:]
                    elif linea.startswith("data: "):
                        datos = json.loads(linea[6:])
                        if evento in ("pausado", "terminado"):
                            final = datos
                        elif evento == "run_error":
                            raise ApiError(500, f"El pedido falló ({datos.get('error')})")
                        else:  # progreso, nodo, skill, modelo, tool: lo que pasa mientras trabaja
                            al_progresar(datos)
        except httpx.TransportError as exc:
            raise ApiCaidaError(f"Se cortó la conexión con {self.base_url}") from exc
        if final is None:
            raise ApiError(500, "La API cerró el pedido sin respuesta")
        return final
