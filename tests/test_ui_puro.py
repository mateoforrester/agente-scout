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


# La tarjeta de una vacante muestra los mismos datos con diseño: la nota con el color de la
# recomendación, y todo lo que viene de la fuente (no confiable) escapado.
def test_encabezado_tarjeta_colores_y_escape():
    vacante = {"titulo": "<script>alert(1)</script> Soporte", "empresa": "ACME & Cía", "modalidad": "remoto",
               "sueldo_min": 900000, "sueldo_max": 1100000, "moneda": "ARS", "fuente": "getonboard",
               "url": "https://example.com/v?a=1&b=2"}
    resultado = {"status": "OK", "recomendacion": "avanzar", "evaluacion": {"fit": 76},
                 "restricciones_violadas": [], "falta_info": ["sueldo"]}
    html = formato.encabezado_tarjeta(vacante, resultado, ya_vista=True)
    assert 'class="sc-nota ok">76%' in html
    assert "<script>" not in html and "&lt;script&gt;" in html and "ACME &amp; Cía" in html
    assert "Remoto" in html and "900.000–1.100.000 ARS" in html and "ya la habías visto" in html
    assert "Falta info: sueldo" in html and 'href="https://example.com/v?a=1&amp;b=2"' in html
    revisar = formato.encabezado_tarjeta({**vacante, "url": "javascript:alert(1)"},
                                         {**resultado, "recomendacion": "revisar", "evaluacion": None,
                                          "restricciones_violadas": ["es presencial"]})
    assert 'class="sc-nota atencion">–' in revisar and "javascript:" not in revisar
    assert "No cumple: es presencial" in revisar


# El detalle de una evaluación: la justificación y las listas de fortalezas (✓) y gaps (△),
# con el texto del modelo escapado.
def test_detalle_evaluacion_listas_y_escape():
    html = formato.detalle_evaluacion({
        "justificacion": "Encaja <b>muy</b> bien.",
        "fortalezas": [{"texto": "Java & Spring"}, {"texto": "SQL"}],
        "gaps": [{"texto": "Seniority no especificado"}],
    })
    assert 'class="sc-justificacion">Encaja &lt;b&gt;muy&lt;/b&gt; bien.' in html
    assert html.count('class="sc-fortaleza"') == 2 and html.count('class="sc-gap"') == 1
    assert "Java &amp; Spring" in html and "✓" in html and "△" in html
    assert formato.detalle_evaluacion({"justificacion": "", "fortalezas": [], "gaps": []}) == ""
