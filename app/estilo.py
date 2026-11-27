"""Paleta y estilos del panel "Qué está haciendo Scout", en un solo lugar.

Leyenda de colores: azul ejecutando,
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

/* ---- Diseño general ---- */
[data-testid="stMainBlockContainer"] {padding-top:2.2rem}
[data-testid="stSidebarUserContent"] {padding-top:1.2rem}
h3, [data-testid="stHeading"] h3 {letter-spacing:-.01em}

/* Marca en la barra lateral */
.sc-marca {display:flex;align-items:center;gap:.6rem;margin-bottom:.35rem}
.sc-marca svg {flex:none}
.sc-marca .nombre {font-size:1.45rem;font-weight:700;letter-spacing:-.02em;color:#0f172a}
.sc-bajada {font-size:.84rem;color:#475569;line-height:1.45;margin:.1rem 0 .7rem 0}
.sc-modo {display:flex;align-items:flex-start;gap:.45rem;font-size:.76rem;font-weight:500;line-height:1.4;
  padding:.4rem .65rem;border-radius:.6rem;border:1px solid;margin-bottom:1rem}
.sc-modo .punto {flex:none;width:.5rem;height:.5rem;margin-top:.3rem;border-radius:50%;background:currentColor}
.sc-modo.real {color:#15803d;background:#f0fdf4;border-color:#bbf7d0}
.sc-modo.mixto {color:#a16207;background:#fefce8;border-color:#fde68a}
.sc-modo.demo {color:#475569;background:#f1f5f9;border-color:#cbd5e1}

/* Menú ⋮ de cada conversación: solo los tres puntos, sin la flecha ni el borde del botón */
[data-testid="stSidebar"] [data-testid="stPopoverButton"] {border:none;background:transparent;
  padding:.15rem .45rem;min-height:0;font-size:1.15rem;color:#475569}
[data-testid="stSidebar"] [data-testid="stPopoverButton"]:hover {background:#e2e8f0}
[data-testid="stSidebar"] [data-testid="stPopoverButton"] div[aria-hidden="true"] {display:none}

/* Tarjetas de vacantes */
.sc-tarjeta {display:flex;gap:.9rem;align-items:flex-start}
.sc-nota {flex:none;width:3.1rem;height:3.1rem;border-radius:.8rem;display:flex;align-items:center;
  justify-content:center;font-weight:700;font-size:.95rem;border:1.5px solid}
.sc-nota.ok {color:#15803d;background:#f0fdf4;border-color:#86efac}
.sc-nota.atencion {color:#b45309;background:#fffbeb;border-color:#fcd34d}
.sc-nota.no {color:#b91c1c;background:#fef2f2;border-color:#fca5a5}
.sc-nota.neutro {color:#475569;background:#f8fafc;border-color:#cbd5e1}
.sc-cuerpo {min-width:0}
.sc-titulo {font-weight:600;font-size:1rem;color:#0f172a;line-height:1.35}
.sc-empresa {font-weight:400;color:#475569}
.sc-datos, .sc-avisos {display:flex;flex-wrap:wrap;gap:.35rem;margin-top:.45rem}
.sc-dato {font-size:.76rem;padding:.14rem .55rem;border-radius:999px;background:#f1f5f9;color:#334155;
  border:1px solid #e2e8f0;text-decoration:none !important}
.sc-link {color:#1d4ed8 !important;background:#eff6ff;border-color:#bfdbfe}
.sc-vista {background:#f5f3ff;color:#6d28d9;border-color:#ddd6fe}
.sc-aviso {font-size:.75rem;padding:.12rem .55rem;border-radius:.4rem;border:1px solid}
.sc-aviso.no {color:#b91c1c;background:#fef2f2;border-color:#fecaca}
.sc-aviso.atencion {color:#b45309;background:#fffbeb;border-color:#fde68a}

/* Espacio entre los datos de la tarjeta (modalidad, sueldo, link) y "Detalle y feedback" */
.sc-tarjeta {margin-bottom:1rem}

/* Detalle de la evaluación: justificación liviana; fortalezas y gaps en listas */
.sc-justificacion {font-size:.86rem;color:#64748b;line-height:1.55;margin:0 0 .7rem 0}
.sc-hallazgos {list-style:none;padding:0;margin:0 0 .4rem 0}
.sc-hallazgos li {display:flex;gap:.5rem;font-size:.9rem;line-height:1.45;padding:.18rem 0;color:#0f172a}
.sc-hallazgos .marca {flex:none;width:1.1rem;font-weight:700;text-align:center}
.sc-fortaleza .marca {color:#16a34a}
.sc-gap .marca {color:#d97706}

/* Aviso de vacantes por evaluar, al final del mensaje de vacantes */
.sc-pendientes {font-size:.86rem;color:#334155;background:#f1f5f9;border:1px solid #e2e8f0;
  border-radius:.6rem;padding:.5rem .8rem;margin-top:.3rem}

/* Pausas para la decisión humana: borde ámbar a la izquierda */
[class*="st-key-sc_pausa"] {border-left:4px solid #f59e0b !important;background:#fffdf7;
  border-radius:.7rem !important}
.sc-pausa-etiqueta {display:inline-flex;align-items:center;gap:.35rem;font-size:.74rem;font-weight:600;
  color:#b45309;background:#fef3c7;border-radius:999px;padding:.15rem .6rem;margin-bottom:.35rem}

/* Vista previa del CV: títulos a escala de documento, no de página */
[class*="st-key-sc_cv_vista"] h1 {font-size:1.45rem !important;margin:.2rem 0 .1rem 0}
[class*="st-key-sc_cv_vista"] h2 {font-size:1.05rem !important;margin:.9rem 0 .2rem 0;padding-bottom:.2rem;
  border-bottom:1px solid #e2e8f0;color:#1e3a8a}
[class*="st-key-sc_cv_vista"] h3 {font-size:.95rem !important;margin:.5rem 0 .1rem 0}
[class*="st-key-sc_cv_vista"] p, [class*="st-key-sc_cv_vista"] li {font-size:.9rem}
</style>
"""

# Logo: una brújula simple en un círculo azul (SVG inline, sin archivos externos).
LOGO = """<svg width="34" height="34" viewBox="0 0 34 34" aria-hidden="true">
<circle cx="17" cy="17" r="16" fill="#2563EB"/>
<circle cx="17" cy="17" r="10.5" fill="none" stroke="#ffffff" stroke-opacity=".55" stroke-width="1.5"/>
<path d="M17 8.5 L20.2 17 L17 25.5 L13.8 17 Z" fill="#ffffff"/>
<path d="M17 8.5 L20.2 17 L13.8 17 Z" fill="#fca5a5"/>
<circle cx="17" cy="17" r="1.6" fill="#2563EB"/>
</svg>"""
