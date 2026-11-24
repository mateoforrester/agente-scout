"""Arma el dibujo del grafo de Scout (lenguaje DOT de Graphviz) con el color de cada nodo.

Función pura y testeable sin Streamlit. Los nodos, las aristas y sus fichas vienen de la API
(`/arquitectura`, leída del grafo compilado): acá no hay ningún nombre de nodo escrito a mano.
Colores: leyenda del laboratorio de la Clase 13 (ver `estilo.py`).
"""

from __future__ import annotations

from html import escape

from estilo import ARISTA_RECORRIDA, ARISTA_SIN_RECORRER, COLORES, SELECCIONADO, TEXTO_NODO, TEXTO_SECUNDARIO


def construir_dot(arquitectura: dict, estado_nodos: dict[str, str] | None = None,
                  aristas_recorridas: list[list[str]] | None = None, seleccionado: str | None = None) -> str:
    """DOT del grafo: nodos con relleno y borde según su estado; aristas condicionales punteadas.

    Args:
        arquitectura: `{"nodos": [...], "aristas": [{"origen", "destino", "condicional"}], "nodos_info": {...}}`.
        estado_nodos: `{nodo: corriendo|hecho|esperando|error|sin_ejecutar}` (lo que no está: sin_ejecutar).
        aristas_recorridas: Pares `[origen, destino]` que se recorrieron en el pedido.
        seleccionado: Nodo elegido en el panel (borde violeta, como en el laboratorio de C13).
    """
    estado_nodos = estado_nodos or {}
    recorridas = {tuple(a) for a in (aristas_recorridas or [])}
    info = arquitectura.get("nodos_info") or {}
    nodos = arquitectura.get("nodos", [])
    fila = {n: (info.get(n) or {}).get("fila", 99) for n in nodos}
    lineas = [
        "digraph scout {",
        '  graph [rankdir=TB, bgcolor="transparent", newrank=true, nodesep=0.45, ranksep=0.32, pad=0.1];',
        f'  node [shape=box, style="rounded,filled", fontname="Helvetica", fontsize=12, fontcolor="{TEXTO_NODO}",'
        ' margin="0.16,0.07", height=0.46];',
        '  edge [arrowsize=0.6];',
    ]
    # Primero el camino principal (centro) y después los desvíos (costado): así quedan a la derecha.
    ordenados = sorted(nodos, key=lambda n: ((info.get(n) or {}).get("lado") == "costado", fila[n]))
    for nodo in ordenados:
        estado = estado_nodos.get(nodo, "sin_ejecutar")
        relleno, borde = COLORES.get(estado, COLORES["sin_ejecutar"])
        subtitulo = (info.get(nodo) or {}).get("subtitulo", "")
        etiqueta = f"<<b>{escape(nodo)}</b>"
        if subtitulo:
            etiqueta += f'<br/><font point-size="10" color="{TEXTO_SECUNDARIO}">{escape(subtitulo)}</font>'
        etiqueta += ">"
        grosor = 3 if estado in ("corriendo", "esperando") or nodo == seleccionado else 1.6
        color_borde = SELECCIONADO if nodo == seleccionado else borde
        # `group`: los nodos del camino principal quedan en una misma columna, bien derechos.
        grupo = "principal" if (info.get(nodo) or {}).get("lado") != "costado" else nodo
        lineas.append(f'  "{nodo}" [label={etiqueta}, fillcolor="{relleno}", color="{color_borde}", '
                      f'penwidth={grosor}, group="{grupo}"];')
    # Misma fila = misma altura (la fila sale de la ficha de cada nodo, en el backend).
    for numero in sorted(set(fila.values())):
        mismos = [n for n in ordenados if fila[n] == numero]
        if len(mismos) > 1:
            lineas.append("  { rank=same; " + " ".join(f'"{n}";' for n in mismos) + " }")
    for arista in arquitectura.get("aristas", []):
        origen, destino = arista["origen"], arista["destino"]
        if origen not in fila or destino not in fila:
            continue  # nodos internos de LangGraph (__start__, __end__)
        recorrida = (origen, destino) in recorridas
        vuelta = fila[destino] <= fila[origen]
        if vuelta and not recorrida and fila[origen] - fila[destino] > 1:
            continue  # las vueltas largas (a decidir) se dibujan solo cuando ocurren: si no, ensucian el grafo
        estilo = "dashed" if arista.get("condicional") else "solid"
        color = ARISTA_RECORRIDA if recorrida else ARISTA_SIN_RECORRER
        atributos = [f"style={estilo}", f'color="{color}"', f"penwidth={1.8 if recorrida else 1}"]
        if vuelta:
            atributos.append("constraint=false")  # una vuelta atrás no desarma el orden de arriba hacia abajo
        elif all((info.get(n) or {}).get("lado") != "costado" for n in (origen, destino)):
            atributos.append("weight=6")  # el camino principal, bien derecho
        lineas.append(f'  "{origen}" -> "{destino}" [{", ".join(atributos)}];')
    lineas.append("}")
    return "\n".join(lineas)
