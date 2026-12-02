"""Interfaz de Scout (Streamlit): un cliente de la API.

Uso (desde `scout/`), con la API levantada:
    uvicorn scout.api:app --app-dir src --port 8000
    streamlit run app/streamlit_app.py            # o, las dos juntas: python scripts/levantar.py

La pantalla **no importa el agente**, no lee las bases ni los checkpoints: todo pasa por
FastAPI (`cliente_api.py`), que es la única puerta de entrada al agente. Las decisiones
(aprobar, editar, rechazar) viajan con el `action_id`, la versión y el hash que devolvió la API:
una decisión vieja o un doble click los rechaza el backend (409), no la pantalla.

`st.session_state` solo recuerda qué conversación estás mirando y si estás editando: el estado
del agente vive en el backend.
"""

from __future__ import annotations

from html import escape
from pathlib import Path
import sys

import streamlit as st

sys.path.insert(0, str(Path(__file__).resolve().parent))

from cliente_api import ApiCaidaError, ApiError, ClienteScout  # noqa: E402
import formato  # noqa: E402
from estilo import CSS, LOGO  # noqa: E402
from panel import Panel  # noqa: E402

ACTOR = "usuario"  # quién decide en esta pantalla (en el chat no se marca como "desde la API")
MODALIDADES = formato.MODALIDADES
SENIORITIES = ["", "trainee", "junior", "semi_senior", "senior", "lead"]
# Ícono de Scout (pestaña del navegador y avatar del chat); el usuario lleva el ícono de persona.
ICONO = str(Path(__file__).parent / "assets" / "scout_pestana.png")
AVATAR = {"assistant": ICONO, "user": ":material/person:"}

st.set_page_config(page_title="Scout", page_icon=ICONO, layout="wide")


@st.cache_resource
def obtener_cliente() -> ClienteScout:
    return ClienteScout()


api = obtener_cliente()

# Antes de dibujar: ¿del otro lado está Scout, listo y en una versión compatible?
try:
    listo = api.verificar()
except ApiCaidaError:
    st.error(f"No encuentro la API de Scout en `{api.base_url}`.")
    st.markdown("Levantala en otra terminal (desde `scout/`):\n\n"
                "```bash\nuvicorn scout.api:app --app-dir src --port 8000\n```\n\n"
                "o levantá las dos cosas juntas con `python scripts/levantar.py`. "
                "Si usás otro puerto, indicalo en `SCOUT_API_URL`.")
    st.stop()
except ApiError as exc:
    st.error(exc.detalle)
    st.stop()

st.markdown(CSS, unsafe_allow_html=True)
# El grafo (nodos, aristas y fichas) sale del grafo compilado, vía la API: no se escribe a mano acá.
if "arquitectura" not in st.session_state:
    st.session_state["arquitectura"] = api.get("/arquitectura")
arquitectura = st.session_state["arquitectura"]
# El panel "Actividad del agente", si está visible (lo actualiza `_hacer_en_vivo` mientras trabaja).
PANEL: Panel | None = None
# Lugar del chat donde aparece "Scout está trabajando…" (abajo de los mensajes, no a lo ancho de la página).
ZONA_TRABAJO = None


# ---------------------------------------------------------------------------
# Ayudas
# ---------------------------------------------------------------------------

def _filas(valor) -> list[dict]:
    """`st.data_editor` puede devolver lista o DataFrame según la versión."""
    filas = valor.to_dict("records") if hasattr(valor, "to_dict") else list(valor or [])
    return [{k: (None if v in ("", None) or v != v else v) for k, v in fila.items()} for fila in filas
            if any(v not in ("", None) and v == v for v in fila.values())]


def _lista(texto: str) -> list[str]:
    return [parte.strip() for parte in texto.replace("\n", ",").split(",") if parte.strip()]


def _mostrar_error(exc: ApiError) -> None:
    if exc.status == 409:
        st.session_state["aviso"] = f"Eso ya se respondió o cambió mientras tanto ({exc.detalle}). Te muestro lo actual."
    elif exc.status == 503:  # Gemini no respondió: el chat ya tiene el mensaje completo, acá solo un aviso corto
        st.session_state["aviso"] = "Gemini no respondió: te dejé el detalle en el chat."
    else:
        st.session_state["error"] = exc.detalle


def _hacer(accion, *args, **kwargs) -> None:
    """Una acción rápida contra la API y volver a dibujar."""
    with st.spinner("Scout está trabajando…"):
        try:
            accion(*args, **kwargs)
        except ApiError as exc:
            _mostrar_error(exc)
        except ApiCaidaError as exc:
            st.session_state["error"] = str(exc)
    st.rerun()


def _hacer_en_vivo(ruta: str, cuerpo: dict, descripcion: str) -> None:
    """Lo que hace trabajar al agente: muestra cada paso **mientras** trabaja (eventos SSE de la API).

    El recuadro del chat muestra los avisos legibles; el panel, si está visible, pinta el nodo que
    corre, suma contadores y escribe la traza en vivo.
    """
    if PANEL is not None:
        PANEL.empezar(descripcion)
    # Desde la caja de texto, el recuadro va al final del chat; desde un botón, queda donde está el botón.
    lugar = ZONA_TRABAJO.container() if ZONA_TRABAJO is not None else st.container()
    with lugar, st.status("Scout está trabajando…", expanded=True) as estado:
        def al_progresar(evento: dict) -> None:
            if evento.get("tipo") == "progreso":
                estado.update(label=f"{evento['mensaje']}…")
                estado.write(f"• {evento['mensaje']}")
            if PANEL is not None:
                PANEL.actualizar(evento)

        try:
            final = api.en_vivo(ruta, cuerpo, al_progresar)
            pausa = final.get("estado") == "esperando_decision"
            estado.update(label="Esperando tu decisión" if pausa else "Listo", state="complete", expanded=False)
        except ApiError as exc:
            estado.update(label="No se pudo completar", state="error")
            _mostrar_error(exc)
        except ApiCaidaError as exc:
            estado.update(label="Se cortó la conexión", state="error")
            st.session_state["error"] = str(exc)
    st.rerun()


def _decision(pausa: dict, decision: str, **extra) -> dict:
    """La decisión cita exactamente la pausa que devolvió la API (nunca un hash propio)."""
    return {"decision": decision, "actor": ACTOR, "action_id": pausa["action_id"],
            "proposal_version": pausa["version"], "args_hash": pausa["args_hash"], **extra}


_DESCRIPCION_DECISION = {"approve": "Seguir con tu aprobación", "edit": "Revisar tu edición", "reject": "Seguir sin esa propuesta"}


def _decidir(run_id: str, pausa: dict, decision: str, **extra) -> None:
    _hacer_en_vivo(f"/runs/{run_id}/decisiones/stream", _decision(pausa, decision, **extra),
                   _DESCRIPCION_DECISION[decision])


# ---------------------------------------------------------------------------
# Datos del usuario (todo desde la API)
# ---------------------------------------------------------------------------

try:
    memoria = api.get("/perfil")
except ApiError:
    memoria = None  # 404: todavía no hay perfil
perfil = memoria["perfil"] if memoria else None
prefs = memoria["preferencias"] if memoria else None
modo = listo["modo"]

# Barra lateral, de lo más usado a lo menos usado: conversaciones → tu perfil → opciones (al fondo,
# lo que casi no se toca y lo irreversible: borrar todo). Se completa más abajo, cuando ya se sabe
# qué conversación está abierta.
# En modo real no hace falta aviso; solo se avisa cuando los datos o el modelo no son reales.
_AVISOS_DE_MODO = {
    "real_con_vacantes_de_ejemplo": ("mixto", "Gemini real con vacantes de ejemplo (SCOUT_OFFLINE=1)"),
}
with st.sidebar:
    aviso_modo = "" if modo == "real" else '<span class="sc-modo {}"><span class="punto"></span>{}</span>'.format(
        *_AVISOS_DE_MODO.get(modo, ("demo", "Modo demo · vacantes ficticias y modelo simulado (sin API key)")))
    st.markdown(f'<div class="sc-marca">{LOGO}<span class="nombre">Scout</span></div>'
                '<div class="sc-bajada">Busca, evalúa y adapta tu CV; <b>nunca se postula por vos</b>.</div>'
                + aviso_modo, unsafe_allow_html=True)


# ---------------------------------------------------------------------------
# Perfil en el chat: CV adjunto → borrador → formulario → confirmar (Write Gate)
# ---------------------------------------------------------------------------

def formulario_perfil(mensaje: dict, base: dict, prefs_actuales: dict | None) -> None:
    contacto = base.get("contacto") if isinstance(base.get("contacto"), dict) else {}
    k = f"perfil-{mensaje['id']}"
    with st.form(k):
        st.markdown("**Tu perfil**")
        c1, c2 = st.columns(2)
        nombre = c1.text_input("Nombre", base.get("nombre") or "", key=f"{k}-nombre")
        seniority = c2.selectbox("Seniority", SENIORITIES, index=SENIORITIES.index(base.get("seniority") or ""),
                                 key=f"{k}-sen")
        resumen = st.text_area("Resumen", base.get("resumen") or "", height=90, key=f"{k}-res")
        skills = st.text_area("Habilidades (una por línea o separadas por coma)",
                              "\n".join(s["nombre"] for s in base.get("skills", [])), height=120, key=f"{k}-skills")
        st.markdown("**Experiencia**")
        experiencias = st.data_editor(
            [{c: e.get(c) for c in ("rol", "empresa", "inicio", "fin", "descripcion")}
             for e in base.get("experiencias", [])] or [{"rol": "", "empresa": "", "inicio": "", "fin": "", "descripcion": ""}],
            num_rows="dynamic", width="stretch", key=f"{k}-exp")
        st.markdown("**Educación**")
        educacion = st.data_editor(
            [{c: e.get(c) for c in ("titulo", "institucion", "inicio", "fin")} for e in base.get("educacion", [])]
            or [{"titulo": "", "institucion": "", "inicio": "", "fin": ""}],
            num_rows="dynamic", width="stretch", key=f"{k}-edu")
        st.markdown("**Certificaciones, matrículas y licencias**")
        certificaciones = st.data_editor(
            [{c: e.get(c) for c in ("nombre", "emisor", "anio")} for e in base.get("certificaciones", [])]
            or [{"nombre": "", "emisor": "", "anio": None}],
            num_rows="dynamic", width="stretch", key=f"{k}-cert")
        st.markdown("**Idiomas**")
        idiomas = st.data_editor(
            [{c: e.get(c) for c in ("idioma", "nivel")} for e in base.get("idiomas", [])]
            or [{"idioma": "", "nivel": ""}],
            num_rows="dynamic", width="stretch", key=f"{k}-idiomas")
        st.markdown("**Contacto** (no se envía al modelo: se agrega al encabezado del CV)")
        k1, k2, k3, k4 = st.columns(4)
        email = k1.text_input("Email", contacto.get("email") or "", key=f"{k}-email")
        telefono = k2.text_input("Teléfono", contacto.get("telefono") or "", key=f"{k}-tel")
        ciudad = k3.text_input("Ciudad", contacto.get("ciudad") or "", key=f"{k}-ciudad")
        linkedin = k4.text_input("LinkedIn", contacto.get("linkedin") or "", key=f"{k}-linkedin")

        st.markdown("**Qué buscás** (tu CV no lo dice)")
        p = prefs_actuales or {}
        p1, p2, p3 = st.columns(3)
        modalidad = p1.multiselect("Modalidad (vacío = cualquiera)", list(MODALIDADES),
                                   default=p.get("modalidad") or [], format_func=MODALIDADES.get, key=f"{k}-mod",
                                   placeholder="Cualquiera")
        sueldo = p2.number_input("Sueldo mínimo mensual (0 = sin mínimo)", min_value=0.0,
                                 value=float(p.get("sueldo_minimo") or 0), step=100.0, key=f"{k}-sueldo")
        monedas = ["USD", "ARS", "EUR"]
        moneda = p3.selectbox("Moneda", monedas, index=monedas.index(p.get("moneda") or "USD"), key=f"{k}-moneda")
        q1, q2 = st.columns(2)
        pais = q1.text_input("País de residencia (código, ej. AR)", p.get("pais_residencia") or "AR", key=f"{k}-pais")
        roles = q2.text_input("Roles que buscás (separados por coma)", ", ".join(p.get("roles_buscados") or []),
                              key=f"{k}-roles")
        sectores = st.text_input("Sectores a evitar (separados por coma)", ", ".join(p.get("sectores_evitar") or []),
                                 key=f"{k}-sect")
        otras = st.text_input("Otras condiciones (separadas por coma)", ", ".join(p.get("otras_restricciones") or []),
                              key=f"{k}-otras")

        if st.form_submit_button("Confirmar perfil y preferencias", type="primary"):
            # La pantalla solo junta lo que escribiste: valida y guarda el servidor (422 si algo no cierra).
            cuerpo = {
                "mensaje_id": mensaje["id"],
                "perfil": {
                    "nombre": nombre or None, "seniority": seniority or None, "resumen": resumen,
                    "skills": [{"nombre": s} for s in _lista(skills)],
                    "experiencias": _filas(experiencias), "educacion": _filas(educacion),
                    "certificaciones": _filas(certificaciones), "idiomas": _filas(idiomas),
                    "contacto": {"email": email or None, "telefono": telefono or None,
                                 "ciudad": ciudad or None, "linkedin": linkedin or None},
                },
                "preferencias": {
                    "modalidad": modalidad, "sueldo_minimo": sueldo or None, "moneda": moneda if sueldo else None,
                    "pais_residencia": pais or None, "roles_buscados": _lista(roles),
                    "sectores_evitar": _lista(sectores), "otras_restricciones": _lista(otras),
                },
            }
            _hacer(api.post, f"/conversaciones/{conv_id}/perfil/confirmacion", cuerpo)


def mensaje_perfil(mensaje: dict, vigente: bool) -> None:
    datos = mensaje["datos"] or {}
    st.markdown(mensaje["content"])
    if mensaje["respondida"]:
        st.caption("(confirmado)")
        return
    if not vigente:
        st.caption("(reemplazado por uno más nuevo)")
        return
    for aviso in datos.get("avisos", []):
        st.warning(aviso)
    if datos.get("hay_perfil") and not datos.get("es_actual"):
        cambios = datos.get("cambios", [])
        with st.expander(f"Qué cambia respecto de tu perfil actual ({len(cambios)})", expanded=bool(cambios)):
            st.write("\n".join(f"- {c}" for c in cambios) or "Sin cambios.")
            st.caption("Nada se reemplaza hasta que confirmes.")
    formulario_perfil(mensaje, datos.get("perfil") or {}, prefs)


# ---------------------------------------------------------------------------
# Chat: todo lo que hace Scout aparece como mensajes
# ---------------------------------------------------------------------------

def tarjeta_vacante(vacante: dict, resultado: dict, clave: str, ya_vista: bool = False) -> None:
    ev = resultado.get("evaluacion")
    with st.container(border=True, key=f"sc_tarjeta_{clave}"):
        c1, c2 = st.columns([5, 2])
        c1.markdown(formato.encabezado_tarjeta(vacante, resultado, ya_vista), unsafe_allow_html=True)
        if not resultado.get("restricciones_violadas") and c2.button("Adaptar CV", key=f"adaptar-{clave}"):
            _hacer_en_vivo(f"/conversaciones/{conv_id}/adaptaciones/stream", {"vacante_id": vacante["id"]},
                           f"Adaptar el CV para {vacante['titulo']}")
        with st.expander("Detalle y feedback"):
            if ev:
                st.markdown(formato.detalle_evaluacion(ev), unsafe_allow_html=True)
            for aviso in resultado.get("advertencias", []):
                st.caption(f"Aviso: {aviso}")
            if resultado.get("error"):
                st.error(resultado["error"])
            # Enter solo guarda el texto: el feedback se manda con 👍 o 👎 (lo dice el ejemplo del campo).
            m, f1, f2 = st.columns([5, 2, 2.4], vertical_alignment="bottom", gap="small")
            motivo = m.text_input("Motivo (opcional)", key=f"motivo-{clave}",
                                  placeholder="ej.: es presencial · después tocá 👍 o 👎")
            for columna, interes, etiqueta in ((f1, True, "👍 Me interesa"), (f2, False, "👎 No me interesa")):
                if columna.button(etiqueta, key=f"{'si' if interes else 'no'}-{clave}"):
                    _hacer(api.post, f"/conversaciones/{conv_id}/feedback",
                           {"vacante_id": vacante["id"], "interes": interes, "motivo": motivo or None})


def mensaje_vacantes(mensaje: dict, tarjetas: dict) -> None:
    datos = mensaje["datos"] or {}
    st.markdown(datos.get("encabezado") or mensaje["content"])
    for vacante_id in datos.get("ids", []):
        if vacante_id in tarjetas and tarjetas[vacante_id]["evaluacion"]:
            tarjeta_vacante(tarjetas[vacante_id]["vacante"], tarjetas[vacante_id]["evaluacion"],
                            f"{mensaje['id']}-{vacante_id}",
                            ya_vista=vacante_id in set(datos.get("reutilizadas", [])))
    if datos.get("descartadas"):
        with st.expander(f"▸ {len(datos['descartadas'])} descartadas (ver por qué)"):
            for d in datos["descartadas"]:
                st.write(f"- **{d['titulo']}**: {d['motivo']}")
    if datos.get("pendientes"):
        cantidad = len(datos["pendientes"])
        st.markdown(f'<div class="sc-pendientes">Quedan <b>{cantidad} {"vacante" if cantidad == 1 else "vacantes"}</b> '
                    "por evaluar.</div>", unsafe_allow_html=True)


ETIQUETA_PAUSA = '<span class="sc-pausa-etiqueta">⏸ Esperando tu decisión</span>'


def mensaje_propuesta(mensaje: dict) -> None:
    pausa = mensaje["activo"]
    if pausa is None:
        st.markdown(mensaje["content"])
        return
    clave, run_id = f"{mensaje['id']}", mensaje["datos"]["run_id"]
    with st.container(border=True, key=f"sc_pausa_prop_{clave}"):
        st.markdown(ETIQUETA_PAUSA, unsafe_allow_html=True)
        st.markdown(mensaje["content"])
        if pausa.get("error"):
            st.error(pausa["error"])
        st.caption(pausa["motivo"])
        if (pausa.get("vacante") or {}).get("url"):
            st.markdown(f"[Ver la vacante]({pausa['vacante']['url']})")
        comentario = st.text_input("Comentario (si rechazás)", key=f"com-{clave}")
        b1, b2 = st.columns(2)
        if b1.button("✅ Sí, adaptalo", key=f"ok-{clave}", type="primary"):
            _decidir(run_id, pausa, "approve")
        if b2.button("✖️ No", key=f"no-{clave}"):
            _decidir(run_id, pausa, "reject", comment=comentario)


def mensaje_cv(mensaje: dict) -> None:
    pausa = mensaje["activo"]
    if pausa is None:
        st.markdown(mensaje["content"])
        st.caption("(versión ya revisada)")
        return
    with st.container(border=True, key=f"sc_pausa_cv_{mensaje['id']}"):
        st.markdown(ETIQUETA_PAUSA, unsafe_allow_html=True)
        st.markdown(mensaje["content"])
        _revision_cv(mensaje, pausa)


def _revision_cv(mensaje: dict, pausa: dict) -> None:
    run_id, clave = mensaje["datos"]["run_id"], f"{mensaje['id']}"
    contenido = pausa["args"]["contenido"]
    if pausa.get("error"):
        st.error(pausa["error"])
    st.caption("Es un documento nuevo para esta vacante: tu perfil y tu CV original no cambian.")
    for aviso in pausa.get("avisos", []):
        st.warning(aviso)
    for sugerencia in pausa.get("sugerencias", []):
        st.info(f"💡 {sugerencia}")
    if pausa.get("diff"):
        with st.expander("Qué cambiaste en la última edición"):
            st.code(pausa["diff"], language="diff")

    if st.session_state.get("editando") == clave:
        st.caption("`#` nombre · `##` sección · `###` cargo · `-` punto de una lista")
        editado = st.text_area("Editá tu CV", contenido, height=480, key=f"txt-{clave}")
        e1, e2 = st.columns(2)
        if e1.button("Guardar edición", key=f"save-{clave}", type="primary"):
            st.session_state.pop("editando", None)
            _decidir(run_id, pausa, "edit", edited_args={"contenido": editado})
        if e2.button("Cancelar", key=f"cancel-{clave}"):
            st.session_state.pop("editando", None)
            st.rerun()
        return

    with st.container(border=True, key=f"sc_cv_vista_{clave}"):
        st.markdown(contenido)
    b1, b2, b3 = st.columns(3)
    if b1.button("✅ Aceptar", key=f"acc-{clave}", type="primary"):
        _decidir(run_id, pausa, "approve")
    if b2.button("✏️ Editar", key=f"edit-{clave}"):
        st.session_state["editando"] = clave
        st.rerun()
    if b3.button("🗑️ Descartar", key=f"desc-{clave}"):
        _decidir(run_id, pausa, "reject")


def botones_descarga(cv: dict, clave: str) -> None:
    """El PDF se pide a la API recién al hacer click (no en cada redibujo)."""
    vacante_id = cv["vacante_id"]
    nombre = f"CV_{cv.get('empresa') or vacante_id}".replace(" ", "_")[:60]
    d1, d2, d3 = st.columns(3)
    d1.download_button("⬇️ Descargar PDF", data=lambda: api.descargar(f"/cvs/{vacante_id}/pdf"),
                       file_name=f"{nombre}.pdf", mime="application/pdf", key=f"pdf-{clave}")
    d2.download_button("⬇️ Markdown", data=lambda: api.descargar(f"/cvs/{vacante_id}/markdown"),
                       file_name=f"{nombre}.md", key=f"md-{clave}")
    if cv.get("url"):
        d3.markdown(f"[Postularme en la vacante ↗]({cv['url']})")


def mensaje_pregunta(mensaje: dict) -> None:
    st.markdown(f"🧠 {mensaje['content']}")
    if mensaje["respondida"]:
        return
    p1, p2 = st.columns(2)
    for columna, acepta, etiqueta in ((p1, True, "Sí, de ahora en más"), (p2, False, "No, fue solo esta vez")):
        if columna.button(etiqueta, key=f"pref-{'si' if acepta else 'no'}-{mensaje['id']}",
                          type="primary" if acepta else "secondary"):
            _hacer(api.post, f"/conversaciones/{conv_id}/preferencias/respuesta",
                   {"mensaje_id": mensaje["id"], "acepta": acepta})


def mostrar_mensajes() -> None:
    if error := st.session_state.pop("error", None):
        st.error(error)
    if aviso := st.session_state.pop("aviso", None):
        st.info(aviso)
    mensajes = api.get(f"/conversaciones/{conv_id}/mensajes", con_contacto="true")
    ultimo_borrador = max((m["id"] for m in mensajes if m["tipo"] == "perfil_borrador"), default=None)
    # Todas las tarjetas de la pantalla en un solo pedido a la API.
    ids = sorted({i for m in mensajes if m["tipo"] == "vacantes" for i in (m["datos"] or {}).get("ids", [])})
    tarjetas = {t["vacante"]["id"]: t for t in api.get("/vacantes", ids=",".join(ids))} if ids else {}
    finales = {cv["vacante_id"]: cv for cv in api.get("/cvs")} if any(m["tipo"] == "cv_final" for m in mensajes) else {}
    # Costo de cada pedido, debajo de su última respuesta.
    costos = {p["run_id"]: p for p in api.get(f"/conversaciones/{conv_id}/pedidos")} if mensajes else {}
    ultima_de_run = {m["run_id"]: m["id"] for m in mensajes if m["role"] == "assistant" and m.get("run_id")}

    if perfil is None and ultimo_borrador is None:
        with st.chat_message("assistant", avatar=AVATAR["assistant"]):
            st.markdown("¡Hola! Soy Scout: busco vacantes, las evalúo contra tu perfil y te adapto el CV. "
                        "**Nunca me postulo por vos.**\n\nPara empezar, **adjuntá tu CV** (PDF o DOCX) con el 📎 "
                        "de abajo. Antes de mandarlo a Gemini oculto tus datos personales (DNI, teléfono, "
                        "email, dirección).")
            if modo == "demo" and st.button("Usar el perfil de ejemplo (demo)"):
                _hacer(api.post, f"/conversaciones/{conv_id}/perfil/demo")
    elif not mensajes:
        with st.chat_message("assistant", avatar=AVATAR["assistant"]):
            nombre = (perfil.get("nombre") or "").split()
            st.markdown(f"¡Hola{', ' + nombre[0] if nombre else ''}! Contame qué buscás: "
                        "*buscame algo de atención al cliente remoto*, *¿hay vacantes de backend?*…")

    for mensaje in mensajes:
        rol = "user" if mensaje["role"] == "user" else "assistant"
        with st.chat_message(rol, avatar=AVATAR[rol]):
            tipo = mensaje["tipo"]
            if tipo == "perfil_borrador":
                mensaje_perfil(mensaje, vigente=mensaje["id"] == ultimo_borrador)
            elif tipo == "vacantes":
                mensaje_vacantes(mensaje, tarjetas)
            elif tipo == "propuesta":
                mensaje_propuesta(mensaje)
            elif tipo == "cv":
                mensaje_cv(mensaje)
            elif tipo == "pregunta_preferencia":
                mensaje_pregunta(mensaje)
            else:
                st.markdown(mensaje["content"])
            if tipo == "cv_final" and mensaje["datos"]["vacante_id"] in finales:
                botones_descarga(finales[mensaje["datos"]["vacante_id"]], f"{mensaje['id']}")
            pedido = costos.get(mensaje.get("run_id"))
            if pedido and ultima_de_run.get(mensaje["run_id"]) == mensaje["id"] and pedido.get("costo_usd") is not None:
                total = (pedido.get("input_tokens") or 0) + (pedido.get("output_tokens") or 0)
                st.markdown(f'<div class="sc-costo">{formato.tokens(total)} tokens · '
                            f'{formato.usd(pedido["costo_usd"])}</div>', unsafe_allow_html=True)


def entrada_del_chat() -> None:
    entrada = st.chat_input("Escribí o adjuntá tu CV con el 📎", accept_file=True, file_type=["pdf", "docx"])
    if entrada:
        archivos = list(entrada.files or [])
        if archivos:
            archivo = archivos[0]
            _hacer(api.post, f"/conversaciones/{conv_id}/cv",
                   files={"archivo": (archivo.name, archivo.getvalue(), archivo.type or "application/octet-stream")})
        elif entrada.text:
            _hacer_en_vivo(f"/conversaciones/{conv_id}/pedidos/stream", {"texto": entrada.text}, entrada.text)


# ---------------------------------------------------------------------------
# Página: conversaciones en la barra lateral; un chat por conversación
# ---------------------------------------------------------------------------

conversaciones = api.get("/conversaciones")
if st.session_state.get("conv_id") not in {c["conv_id"] for c in conversaciones}:
    if not conversaciones:
        conversaciones = [api.post("/conversaciones")]
    st.session_state["conv_id"] = conversaciones[0]["conv_id"]
conv_id = st.session_state["conv_id"]

# Pausas que quedaron sin mensaje (por ejemplo, tras una caída): una vez por conversación y sesión.
sincronizadas = st.session_state.setdefault("sincronizadas", set())
if conv_id not in sincronizadas:
    api.post(f"/conversaciones/{conv_id}/sincronizar")
    sincronizadas.add(conv_id)

with st.sidebar:
    if st.button("➕ Nueva conversación", width="stretch"):
        st.session_state["conv_id"] = api.post("/conversaciones")["conv_id"]
        st.rerun()
    for c in conversaciones:
        etiqueta = ("⏸ " if c["pendientes"] else "💬 ") + (c["titulo"] or "Conversación nueva")
        if c["conv_id"] == conv_id:
            # La abierta, como fila resaltada (la etiqueta ámbar avisa si espera una decisión tuya).
            espera = '<span class="sc-conv-espera">esperando tu decisión</span>' if c["pendientes"] else ""
            st.markdown(f'<div class="sc-conv-abierta"><span class="titulo">{escape(c["titulo"] or "Conversación nueva")}'
                        f"</span>{espera}</div>", unsafe_allow_html=True)
            continue
        # Las otras conversaciones: el nombre para abrirla y el menú ⋮ para borrarla (abrir el menú
        # y tocar "Borrar conversación": dos clics). La abierta no se borra mientras la estás usando.
        col_nombre, col_menu = st.columns([6, 1], vertical_alignment="center", gap="small")
        if col_nombre.button(etiqueta, key=f"conv-{c['conv_id']}", width="stretch"):
            st.session_state["conv_id"] = c["conv_id"]
            st.session_state.pop("editando", None)
            st.rerun()
        with col_menu.popover("⋮", help="Opciones de la conversación"):
            if st.button("🗑️ Borrar conversación", key=f"borrar-{c['conv_id']}"):
                api.delete(f"/conversaciones/{c['conv_id']}")
                st.rerun()

    if perfil is not None:
        st.divider()
        st.markdown(f"**👤 {perfil.get('nombre') or 'Tu perfil'}**")
        if st.button("Ver o editar mi perfil", width="stretch"):
            _hacer(api.post, f"/conversaciones/{conv_id}/perfil/edicion")
        finales = api.get("/cvs")
        with st.expander(f"📄 Mis CVs ({len(finales)})"):
            for cv in finales:
                st.write(f"**{cv['titulo']} · {cv['empresa']}**" if cv.get("titulo") else cv["vacante_id"])
                botones_descarga(cv, f"lateral-{cv['vacante_id']}")
            if not finales:
                st.caption("Cuando aceptes un CV adaptado, aparece acá.")
        with st.expander("➕ Pegar una vacante"):
            st.caption("Para vacantes de sitios sin API (Bumeran, LinkedIn, un mail…): Scout la evalúa igual.")
            texto = st.text_area("Texto de la vacante", height=140, key="texto_manual")
            url = st.text_input("Link (opcional)", key="url_manual")
            if st.button("Registrar y evaluar"):
                _hacer(api.post, f"/conversaciones/{conv_id}/vacantes", {"texto": texto, "url": url or None})

    st.divider()
    ver_panel = st.toggle("Mostrar la actividad del agente", value=True, key="ver_panel",
                          help="El grafo, la traza y los costos de lo que hace Scout, en vivo.")
    with st.expander("Privacidad y datos"):
        st.caption("Tu CV se procesa con Gemini, con DNI, teléfono, email y dirección ocultos. "
                   "Todo lo demás queda en tu computadora, y el archivo de tu CV no se guarda.")
        st.caption("**Borrar todo** elimina tu perfil, preferencias, conversaciones, CVs adaptados, el historial "
                   "de cada pedido (checkpoints y traza) y compacta las bases para que no queden restos. "
                   "No se puede deshacer.")
        if st.checkbox("Entiendo: quiero borrar todos mis datos", key="confirmar_borrar_todo") \
                and st.button("Borrar todo", type="primary"):
            try:
                api.delete("/datos", confirmar="true")
            except ApiError as exc:
                _mostrar_error(exc)
            st.session_state.clear()  # incluida la casilla: no queda "armado" para otro borrado
            st.rerun()
        st.caption(f"API: `{api.base_url}` · [Swagger]({api.base_url}/docs)")

if ver_panel:
    # Dos secciones con su propio scroll: si la traza crece, el chat no se mueve. El alto se ajusta
    # a la pantalla con CSS (estilo.py).
    columna_chat, columna_panel = st.columns([11, 9], gap="large")
    # El panel se dibuja antes que el chat: así ya existe cuando un botón del chat hace trabajar al agente.
    with columna_panel, st.container(height=640, key="sc_col_panel", border=False):
        PANEL = Panel(arquitectura, api.get(f"/conversaciones/{conv_id}/inspeccion"))
        PANEL.dibujar()
    with columna_chat, st.container(height=640, key="sc_col_chat", border=False, autoscroll=True):
        mostrar_mensajes()
        ZONA_TRABAJO = st.empty()
else:
    mostrar_mensajes()
    ZONA_TRABAJO = st.empty()
entrada_del_chat()
