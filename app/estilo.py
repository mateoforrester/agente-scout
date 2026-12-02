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
.sc-traza {font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:.76rem;line-height:1.55}
.sc-traza .linea {padding:.05rem 0;border-bottom:1px dashed rgba(148,163,184,.25)}
.sc-traza .hora {opacity:.55;margin-right:.4rem}
.sc-traza .actor {font-weight:700;margin-right:.35rem}
.sc-traza .ok {color:#16a34a} .sc-traza .error {color:#dc2626} .sc-traza .pausa {color:#d97706}
.st-key-sc_traza [data-testid="stCaptionContainer"] {margin:.6rem 0 .2rem 0}
.sc-costo {font-size:.72rem;opacity:.6;margin-top:.2rem}
.sc-total {font-size:.9rem;margin:.2rem 0 .1rem 0}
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
.st-key-sc_traza, .st-key-sc_traza [data-testid="stVerticalBlock"] {gap:0 !important}
.st-key-sc_traza [data-testid="stMarkdownContainer"], .st-key-sc_traza [data-testid="stMarkdown"] {margin-bottom:0 !important}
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
.sc-modo.mixto {color:#a16207;background:#fefce8;border-color:#fde68a}
.sc-modo.demo {color:#475569;background:#f1f5f9;border-color:#cbd5e1}

/* ---- Look general: fondo gris muy claro, superficies blancas con sombra suave ---- */
[data-testid="stAppViewContainer"], [data-testid="stMain"], [data-testid="stBottom"] > div {background:#f6f7fb}
[data-testid="stSidebar"] {background:#ffffff;border-right:1px solid #e8ebf1}
@keyframes sc-aparece {from {opacity:0;transform:translateY(4px)} to {opacity:1;transform:none}}

/* Chat: tus mensajes como burbuja a la derecha; los de Scout sin caja, a la izquierda */
[data-testid="stChatMessage"] {background:transparent;padding:.35rem 0;animation:sc-aparece .25s ease-out}
[data-testid="stChatMessage"]:has([aria-label="Chat message from user"]) {flex-direction:row-reverse;
  margin-left:auto;width:fit-content;max-width:82%;background:#e9f0ff;border:1px solid #d6e2ff;border-radius:18px 18px 4px 18px;
  padding:.55rem .9rem}
[data-testid="stChatMessage"]:has([aria-label="Chat message from user"]) [data-testid="stChatMessageAvatarCustom"]
  {display:none}
[data-testid="stChatMessageAvatarCustom"] {border-radius:50%;background:#eef2ff;color:#2563eb;border:1px solid #dbe4ff}

/* Tarjetas de vacantes, pausas y CV en revisión: blancas, redondeadas y con sombra suave */
[class*="st-key-sc_tarjeta"], [class*="st-key-sc_pausa"], [class*="st-key-sc_cv_vista"] {background:#ffffff;
  border:1px solid #e6e9f0 !important;border-radius:14px !important;
  box-shadow:0 1px 2px rgba(15,23,42,.04),0 6px 16px rgba(15,23,42,.05)}
[class*="st-key-sc_tarjeta"]:hover {box-shadow:0 1px 2px rgba(15,23,42,.05),0 10px 24px rgba(15,23,42,.08)}

/* Caja de escribir flotante */
[data-testid="stChatInput"] {background:#ffffff;border:1px solid #e3e7ef;border-radius:16px;
  box-shadow:0 8px 28px rgba(15,23,42,.08)}
[data-testid="stChatInputSubmitButton"] {background:#2563eb;color:#ffffff;border-radius:50%}
[data-testid="stChatInputSubmitButton"]:disabled {background:#cbd5e1}

/* Barra lateral: la conversación abierta como fila resaltada */
.sc-conv-abierta {display:flex;flex-direction:column;gap:.25rem;padding:.55rem .75rem;border-radius:10px;
  background:#eef4ff;border:1px solid #d6e2ff;margin:.15rem 0 .35rem 0}
.sc-conv-abierta .titulo {font-weight:600;font-size:.92rem;color:#0f172a;overflow:hidden;text-overflow:ellipsis;
  white-space:nowrap}
.sc-conv-espera {align-self:flex-start;font-size:.7rem;font-weight:600;color:#b45309;background:#fef3c7;
  border-radius:999px;padding:.05rem .5rem}

/* "Ahora": lo que el agente está haciendo en este momento, destacado */
.sc-ahora {padding:.7rem .9rem;border-radius:12px;background:#eef4ff;border:1px solid #d6e2ff;margin-bottom:.4rem}
.sc-ahora .etiqueta {display:flex;align-items:center;gap:.45rem;font-size:.72rem;font-weight:600;
  letter-spacing:.04em;text-transform:uppercase;color:#2563eb}
.sc-ahora .frase {font-size:1.05rem;font-weight:600;color:#0f172a;margin-top:.2rem}
.sc-ahora .pedido {font-size:.8rem;color:#64748b;margin-top:.25rem;overflow:hidden;text-overflow:ellipsis;
  white-space:nowrap}

/* Panel "Actividad del agente" como una tarjeta */
.st-key-sc_col_panel {background:#ffffff;border:1px solid #e6e9f0;border-radius:16px;padding:.4rem 1rem .8rem 1rem;
  box-shadow:0 1px 2px rgba(15,23,42,.04),0 6px 16px rgba(15,23,42,.05)}
.st-key-sc_col_panel h3 {font-size:1.15rem;font-weight:700}
.st-key-sc_col_panel [data-baseweb="tab-list"] {gap:.25rem;background:#f1f5f9;border-radius:10px;padding:.2rem}
.st-key-sc_col_panel [data-baseweb="tab"] {border-radius:8px;padding:.2rem .7rem}
.st-key-sc_col_panel [data-baseweb="tab"][aria-selected="true"] {background:#ffffff;
  box-shadow:0 1px 2px rgba(15,23,42,.08)}
.st-key-sc_col_panel [data-baseweb="tab-highlight"], .st-key-sc_col_panel [data-baseweb="tab-border"] {display:none}

/* Botones: bordes suaves y consistentes */
[data-testid="stBaseButton-secondary"], [data-testid="stBaseButton-primary"] {border-radius:10px}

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
# Logo: una lupa (buscar) con un tilde adentro (encaja). Archivos en app/assets/.
LOGO = """<svg width="34" height="34" viewBox="0 0 64 64" xmlns="http://www.w3.org/2000/svg" aria-hidden="true">
  <defs>
    <linearGradient id="fsc" x1="8" y1="4" x2="58" y2="62" gradientUnits="userSpaceOnUse">
      <stop offset="0" stop-color="#3B82F6"/><stop offset="1" stop-color="#4338CA"/>
    </linearGradient>
    <linearGradient id="bsc" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0" stop-color="#fff" stop-opacity=".22"/><stop offset=".5" stop-color="#fff" stop-opacity="0"/>
    </linearGradient>
  </defs>
  <rect x="2" y="2" width="60" height="60" rx="16" fill="url(#fsc)"/>
  <rect x="2" y="2" width="60" height="60" rx="16" fill="url(#bsc)"/>
  <path d="M37.6 37.6 L47 47" stroke="#fff" stroke-width="7" stroke-linecap="round"/>
  <circle cx="28" cy="28" r="13" fill="#fff" fill-opacity=".12" stroke="#fff" stroke-width="5.6"/>
  <path d="M21.6 28.4 L26.2 33 L34.6 24" fill="none" stroke="#6EE7B7" stroke-width="4.4"
        stroke-linecap="round" stroke-linejoin="round"/>
</svg>"""
