"""Piezas puras de la interfaz (sin Streamlit): el dibujo del grafo y el formato de números."""

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))

import formato  # noqa: E402
from estilo import COLORES, SELECCIONADO  # noqa: E402
from grafo_dot import construir_dot  # noqa: E402

ARQUITECTURA = {
    "nodos": ["preparar", "decidir", "pausa"],
    "aristas": [{"origen": "__start__", "destino": "preparar", "condicional": False},
                {"origen": "preparar", "destino": "decidir", "condicional": True},
                {"origen": "decidir", "destino": "pausa", "condicional": False}],
    "nodos_info": {"decidir": {"subtitulo": "elige la próxima tool"}, "pausa": {"subtitulo": "⏸ <revisá>"}},
}


def test_dot_colores_aristas_y_seleccion():
    dot = construir_dot(ARQUITECTURA, {"preparar": "hecho", "pausa": "esperando"}, [["preparar", "decidir"]], "decidir")
    lineas = {l.split(" [")[0].strip(): l for l in dot.splitlines() if l.strip().startswith('"')}
    assert f'fillcolor="{COLORES["hecho"][0]}"' in lineas['"preparar"']
    assert f'fillcolor="{COLORES["sin_ejecutar"][0]}"' in lineas['"decidir"']  # sin estado = no se ejecutó
    assert f'fillcolor="{COLORES["esperando"][0]}"' in lineas['"pausa"'] and "penwidth=3" in lineas['"pausa"']
    assert f'color="{SELECCIONADO}"' in lineas['"decidir"']
    assert "elige la próxima tool" in dot and "&lt;revisá&gt;" in dot  # el texto se escapa
    assert '"__start__"' not in dot  # los nodos internos de LangGraph no se dibujan
    recorrida = next(l for l in dot.splitlines() if '"preparar" -> "decidir"' in l)
    assert "style=dashed" in recorrida and "penwidth=1.8" in recorrida
    assert "style=solid" in next(l for l in dot.splitlines() if '"decidir" -> "pausa"' in l)


def test_formato():
    assert formato.tokens(0) == "0" and formato.tokens(980) == "980" and formato.tokens(2100) == "2.1k"
    assert formato.tokens(4000) == "4k"
    assert formato.ms(980) == "980 ms" and formato.ms(1792) == "1.8 s" and formato.ms(None) == "–"
    assert formato.usd(0.006348) == "USD 0,0063" and formato.usd(0) == "USD 0" and formato.usd(None) == "USD –"
    assert formato.segundos(13.7) == "14 s" and formato.segundos(2.5) == "2,5 s"
    assert len(formato.hora("2026-11-20T22:40:05.123+00:00")) == 8 and formato.hora(None) == ""
