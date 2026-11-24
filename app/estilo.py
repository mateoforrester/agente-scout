"""Paleta y estilos del panel "Qué está haciendo Scout", en un solo lugar.

Los colores siguen la leyenda del laboratorio de la Clase 13 (`agente_c13`): azul ejecutando,
verde completado, ámbar esperando a la persona, rojo error; gris lo que no se ejecutó. Relleno
suave y borde fuerte; el texto va oscuro sobre el relleno, y los chips usan transparencias para
leerse en tema claro y oscuro de Streamlit.
"""

from __future__ import annotations

# estado → (relleno, borde)
COLORES = {
    "corriendo": ("#dbeafe", "#2563eb"),
    "hecho": ("#dcfce7", "#16a34a"),
    "esperando": ("#fef3c7", "#d97706"),
    "error": ("#fee2e2", "#dc2626"),
    "sin_ejecutar": ("#f1f5f9", "#94a3b8"),
}
TEXTO_NODO = "#0f172a"
TEXTO_SECUNDARIO = "#475569"
ARISTA_RECORRIDA = "#334155"
ARISTA_SIN_RECORRER = "#cbd5e1"
SELECCIONADO = "#7c3aed"

LEYENDA = [
    ("corriendo", "corriendo"), ("hecho", "hecho"), ("esperando", "esperando tu decisión"),
    ("error", "error"), ("sin_ejecutar", "no se ejecutó"),
]

CSS = """
<style>
.sc-estado {display:flex;align-items:center;gap:.5rem;padding:.55rem .8rem;border-radius:.6rem;
  border:1px solid rgba(148,163,184,.45);font-size:.88rem;margin-bottom:.4rem}
.sc-punto {width:.55rem;height:.55rem;border-radius:50%;flex:none}
.sc-punto.vivo {animation:sc-latido 1.2s ease-in-out infinite}
@keyframes sc-latido {0%,100%{opacity:1}50%{opacity:.3}}
.sc-decidido {font-size:.8rem;opacity:.85;margin:.1rem 0 .5rem 0;line-height:1.5}
.sc-quien {font-weight:600;padding:0 .35rem;border-radius:.3rem;background:rgba(148,163,184,.18)}
.sc-leyenda {display:flex;flex-wrap:wrap;gap:.35rem .9rem;font-size:.75rem;opacity:.8;margin:.2rem 0 .6rem 0}
.sc-leyenda span {display:inline-flex;align-items:center;gap:.3rem}
.sc-cuadro {width:.7rem;height:.7rem;border-radius:.2rem;border:2px solid;display:inline-block}
.sc-chips {display:flex;flex-wrap:wrap;gap:.35rem;margin:.1rem 0 .7rem 0}
.sc-chip {font-size:.74rem;padding:.12rem .55rem;border-radius:999px;border:1px solid rgba(148,163,184,.5);
  white-space:nowrap}
.sc-chip b {font-weight:700}
.sc-chip.clase {opacity:.45}
.sc-chip.clase.activa {opacity:1;border-color:rgba(37,99,235,.55);background:rgba(37,99,235,.12)}
.sc-traza {font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:.76rem;line-height:1.55}
.sc-traza .linea {padding:.05rem 0;border-bottom:1px dashed rgba(148,163,184,.25)}
.sc-traza .hora {opacity:.55;margin-right:.4rem}
.sc-traza .actor {font-weight:700;margin-right:.35rem}
.sc-traza .ok {color:#16a34a} .sc-traza .error {color:#dc2626} .sc-traza .pausa {color:#d97706}
.sc-costo {font-size:.72rem;opacity:.6;margin-top:.2rem}
/* Chat y actividad del agente: dos secciones con su propio scroll, del alto de la pantalla. */
.st-key-sc_col_chat, .st-key-sc_col_panel {height:calc(100vh - 210px) !important;min-height:420px}
/* Desplegables de la traza (▸ argumentos y resultado): compactos y en la misma tipografía que las líneas. */
.st-key-sc_traza [data-testid="stExpander"] details {border:none;border-bottom:1px dashed rgba(148,163,184,.25);
  border-radius:0;background:transparent}
.st-key-sc_traza [data-testid="stExpander"] summary {padding:.05rem 0;min-height:0;
  font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:.76rem}
/* Solo el texto: el ícono ▸ de Streamlit es una fuente de íconos y no se toca. */
.st-key-sc_traza [data-testid="stExpander"] summary [data-testid="stMarkdownContainer"] p {font-size:.76rem;
  font-family:ui-monospace,SFMono-Regular,Menlo,monospace}
.st-key-sc_traza [data-testid="stVerticalBlock"] {gap:0}
.st-key-sc_traza [data-testid="stMarkdownContainer"] p {margin:0}
.st-key-sc_traza [data-testid="stExpanderDetails"] {padding:.2rem 0 .5rem 1rem}
.sc-ficha dt {font-size:.72rem;text-transform:uppercase;letter-spacing:.04em;opacity:.6;margin-top:.5rem}
.sc-ficha dd {margin:0 0 .2rem 0;font-size:.86rem}
</style>
"""
