"""Interfaz de Scout (Streamlit).

Uso (desde `scout/`):
    streamlit run app/streamlit_app.py

Sin `GEMINI_API_KEY` (o con `USE_REAL_GEMINI=0`) corre en **modo demo**: vacantes ficticias, un
LLM simulado y el decider guionado, para recorrer todo sin conexión. Con Gemini habilitado usa
el agente real y las fuentes configuradas.

La interfaz no tiene lógica propia: llama al agente (`ScoutAgent`), al repo y a la memoria. Las
decisiones del usuario (aprobar, editar, rechazar) viajan como `HumanDecision` atadas a la
versión de la propuesta, así que un doble click o un rerun de Streamlit no repiten efectos.

El agente se arma con la misma fábrica que la API (`scout/app_factory.py`) y los dos comparten
los datos: lo que se hace por la API aparece en este chat (C14, "dos clientes, un agente").
Mientras el agente trabaja, un recuadro muestra cada paso **en vivo** (`progreso.emitir`).
"""

from __future__ import annotations

from pathlib import Path
import sys

import streamlit as st

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ / "src"))

from scout import inspeccion  # noqa: E402
from scout.app_factory import AgenteArmado, crear_agente  # noqa: E402
from scout.chat import Conversacion  # noqa: E402
from scout.demo import perfil_demo  # noqa: E402
from scout.exportar import cv_a_pdf  # noqa: E402
from scout.hitl import ProposedAction  # noqa: E402
from scout.schemas import Perfil, Preferencias  # noqa: E402
from scout.vacante_manual import VacanteManualError  # noqa: E402

MODALIDADES = {"remoto": "Remoto", "hibrido": "Híbrido", "presencial": "Presencial"}
SENIORITIES = ["", "trainee", "junior", "semi_senior", "senior", "lead"]
ICONO = {"avanzar": "✅", "revisar": "⚠️", "descartar": "⛔"}
ICONO_STATUS = {"FALTA_INFO": "❓", "NO_EVALUABLE": "🚫", "ERROR": "❌"}

st.set_page_config(page_title="Scout", page_icon="🧭", layout="wide")


# ---------------------------------------------------------------------------
# Agente (uno por proceso de Streamlit)
# ---------------------------------------------------------------------------

@st.cache_resource
def obtener_agente() -> AgenteArmado:
    """El agente del proceso (Gemini real o modo demo, según el `.env`), el mismo que usa la API."""
    return crear_agente()


_armado = obtener_agente()
agente, modo_vivo, vacantes_reales = _armado.agente, _armado.modo_vivo, _armado.vacantes_reales
# Scout es de un solo usuario (`SCOUT_USER_ID`); la memoria igual va con namespace por usuario.
USUARIO = agente.user_id


def _filas(valor) -> list[dict]:
    """`st.data_editor` puede devolver lista o DataFrame según la versión."""
    filas = valor.to_dict("records") if hasattr(valor, "to_dict") else list(valor or [])
    return [{k: (None if v in ("", None) or v != v else v) for k, v in fila.items()} for fila in filas
            if any(v not in ("", None) and v == v for v in fila.values())]


def _lista(texto: str) -> list[str]:
    return [parte.strip() for parte in texto.replace("\n", ",").split(",") if parte.strip()]


# ---------------------------------------------------------------------------
# Barra lateral
# ---------------------------------------------------------------------------

perfil = agente.memory.cargar_perfil()
prefs = agente.memory.cargar_preferencias()

with st.sidebar:
    st.title("🧭 Scout")
    st.caption("Tu asistente para buscar trabajo. Busca, evalúa y adapta tu CV; "
               "**nunca se postula por vos**.")
    if modo_vivo and vacantes_reales:
        st.success("Modo real: Gemini + vacantes de Get on Board y Himalayas", icon="🟢")
    elif modo_vivo:
        st.warning("Gemini real con **vacantes de ejemplo** (SCOUT_OFFLINE=1).", icon="🟡")
    else:
        st.info("Modo demo sin API key: vacantes ficticias y un modelo simulado.", icon="🧪")
    if perfil:
        st.write(f"**Perfil:** {perfil.nombre or 'sin nombre'}")
    with st.expander("Privacidad y datos"):
        st.write("Tu CV se procesa con Gemini, con DNI, teléfono, email y dirección ocultos. "
                 "Todo lo demás queda en tu computadora.")
        if st.checkbox("Quiero borrar mi perfil, preferencias e historial") and st.button("Borrar todo", type="primary"):
            agente.memory.borrar_todo(purgar=True)
            agente.repo.borrar_usuario(USUARIO)
            st.session_state.clear()
            st.rerun()


# ---------------------------------------------------------------------------
# Perfil en el chat: CV adjunto → borrador → formulario → confirmar (Write Gate, C10)
# ---------------------------------------------------------------------------

def formulario_perfil(mensaje: dict, base: Perfil, prefs_actuales: Preferencias | None) -> None:
    contacto = base.contacto.model_dump() if base.contacto else {}
    k = f"perfil-{mensaje['id']}"
    with st.form(k):
        st.markdown("**Tu perfil**")
        c1, c2 = st.columns(2)
        nombre = c1.text_input("Nombre", base.nombre or "", key=f"{k}-nombre")
        seniority = c2.selectbox("Seniority", SENIORITIES, index=SENIORITIES.index(base.seniority or ""), key=f"{k}-sen")
        resumen = st.text_area("Resumen", base.resumen, height=90, key=f"{k}-res")
        skills = st.text_area("Habilidades (una por línea o separadas por coma)",
                              "\n".join(s.nombre for s in base.skills), height=120, key=f"{k}-skills")
        st.markdown("**Experiencia**")
        experiencias = st.data_editor(
            [{"rol": e.rol, "empresa": e.empresa, "inicio": e.inicio, "fin": e.fin, "descripcion": e.descripcion}
             for e in base.experiencias] or [{"rol": "", "empresa": "", "inicio": "", "fin": "", "descripcion": ""}],
            num_rows="dynamic", width="stretch", key=f"{k}-exp")
        st.markdown("**Educación**")
        educacion = st.data_editor(
            [{"titulo": e.titulo, "institucion": e.institucion, "inicio": e.inicio, "fin": e.fin} for e in base.educacion]
            or [{"titulo": "", "institucion": "", "inicio": "", "fin": ""}],
            num_rows="dynamic", width="stretch", key=f"{k}-edu")
        st.markdown("**Certificaciones, matrículas y licencias**")
        certificaciones = st.data_editor(
            [{"nombre": c.nombre, "emisor": c.emisor, "anio": c.anio} for c in base.certificaciones]
            or [{"nombre": "", "emisor": "", "anio": None}],
            num_rows="dynamic", width="stretch", key=f"{k}-cert")
        st.markdown("**Idiomas**")
        idiomas = st.data_editor(
            [{"idioma": i.idioma, "nivel": i.nivel} for i in base.idiomas] or [{"idioma": "", "nivel": ""}],
            num_rows="dynamic", width="stretch", key=f"{k}-idiomas")
        st.markdown("**Contacto** (no se envía al modelo: se agrega al encabezado del CV)")
        k1, k2, k3, k4 = st.columns(4)
        email = k1.text_input("Email", contacto.get("email") or "", key=f"{k}-email")
        telefono = k2.text_input("Teléfono", contacto.get("telefono") or "", key=f"{k}-tel")
        ciudad = k3.text_input("Ciudad", contacto.get("ciudad") or "", key=f"{k}-ciudad")
        linkedin = k4.text_input("LinkedIn", contacto.get("linkedin") or "", key=f"{k}-linkedin")

        st.markdown("**Qué buscás** (tu CV no lo dice)")
        p = prefs_actuales or Preferencias()
        p1, p2, p3 = st.columns(3)
        modalidad = p1.multiselect("Modalidad (vacío = cualquiera)", list(MODALIDADES),
                                   default=p.modalidad, format_func=MODALIDADES.get, key=f"{k}-mod",
                                   placeholder="Cualquiera")
        sueldo = p2.number_input("Sueldo mínimo mensual (0 = sin mínimo)", min_value=0.0,
                                 value=float(p.sueldo_minimo or 0), step=100.0, key=f"{k}-sueldo")
        moneda = p3.selectbox("Moneda", ["USD", "ARS", "EUR"], index=["USD", "ARS", "EUR"].index(p.moneda or "USD"),
                              key=f"{k}-moneda")
        q1, q2 = st.columns(2)
        pais = q1.text_input("País de residencia (código, ej. AR)", p.pais_residencia or "AR", key=f"{k}-pais")
        roles = q2.text_input("Roles que buscás (separados por coma)", ", ".join(p.roles_buscados), key=f"{k}-roles")
        sectores = st.text_input("Sectores a evitar (separados por coma)", ", ".join(p.sectores_evitar), key=f"{k}-sect")
        otras = st.text_input("Otras condiciones (separadas por coma)", ", ".join(p.otras_restricciones), key=f"{k}-otras")

        if st.form_submit_button("Confirmar perfil y preferencias", type="primary"):
            try:
                nuevo = Perfil.con_ids({
                    "nombre": nombre or None, "seniority": seniority or None, "resumen": resumen,
                    "skills": [{"nombre": s} for s in _lista(skills)],
                    "experiencias": _filas(experiencias), "educacion": _filas(educacion),
                    "certificaciones": _filas(certificaciones), "idiomas": _filas(idiomas),
                    "contacto": {"email": email or None, "telefono": telefono or None,
                                 "ciudad": ciudad or None, "linkedin": linkedin or None},
                })
                nuevas = Preferencias(
                    modalidad=modalidad, sueldo_minimo=sueldo or None, moneda=moneda if sueldo else None,
                    pais_residencia=pais or None, roles_buscados=_lista(roles), sectores_evitar=_lista(sectores),
                    otras_restricciones=_lista(otras),
                )
            except ValueError as exc:
                st.error(f"Revisá el formulario: {exc}")
                return
            _hacer(conversacion.confirmar_perfil, mensaje, nuevo, nuevas)


def mensaje_perfil(mensaje: dict, vigente: bool) -> None:
    datos = mensaje["datos"] or {}
    st.markdown(mensaje["content"])
    if conversacion.respondida(mensaje):
        st.caption("(confirmado)")
        return
    if not vigente:
        st.caption("(reemplazado por uno más nuevo)")
        return
    for aviso in datos.get("avisos", []):
        st.warning(aviso)
    if datos.get("hay_perfil") and not datos.get("es_actual"):
        cambios = datos["cambios"]
        with st.expander(f"Qué cambia respecto de tu perfil actual ({len(cambios)})", expanded=bool(cambios)):
            st.write("\n".join(f"- {c}" for c in cambios) or "Sin cambios.")
            st.caption("Nada se reemplaza hasta que confirmes.")
    formulario_perfil(mensaje, Perfil.model_validate(datos["perfil"]), prefs)


# ---------------------------------------------------------------------------
# Chat: todo lo que hace Scout aparece como mensajes (scout/chat.py)
# ---------------------------------------------------------------------------

def _hacer(accion, *args, **kwargs) -> None:
    with st.spinner("Scout está trabajando…"):
        try:
            accion(*args, **kwargs)
        except VacanteManualError as exc:
            st.session_state["error"] = str(exc)
    st.rerun()


def _hacer_en_vivo(accion, *args, **kwargs) -> None:
    """Como `_hacer`, pero para lo que corre el agente: muestra cada paso mientras trabaja."""
    with st.status("Scout está trabajando…", expanded=True) as estado:
        def al_progresar(evento: dict) -> None:
            if evento.get("tipo") == "progreso":
                estado.update(label=f"{evento['mensaje']}…")
                estado.write(f"• {evento['mensaje']}")

        respuesta = accion(*args, al_progresar=al_progresar, **kwargs)
        pausa = getattr(respuesta, "estado", None) == "esperando_decision"
        estado.update(label="Esperando tu decisión" if pausa else "Listo", state="complete", expanded=False)
    st.rerun()


def tarjeta_vacante(vacante, resultado, clave: str, ya_vista: bool = False) -> None:
    ev = resultado.evaluacion
    icono = ICONO_STATUS.get(resultado.status, ICONO[resultado.recomendacion])
    sueldo = (f"{vacante.sueldo_min or '?'}–{vacante.sueldo_max or '?'} {vacante.moneda}"
              if (vacante.sueldo_min or vacante.sueldo_max) else "sueldo no informado")
    link = f" · [ver en {vacante.fuente}]({vacante.url})" if vacante.url else ""
    with st.container(border=True):
        c1, c2 = st.columns([5, 2])
        c1.markdown(f"{icono} **{ev.fit if ev else '–'}%** · **{vacante.titulo}** · {vacante.empresa}"
                    + (" · ♻️ *ya la habías visto*" if ya_vista else "") + "  \n"
                    f"{MODALIDADES.get(vacante.modalidad, 'modalidad no informada')} · {sueldo}{link}")
        for restriccion in resultado.restricciones_violadas:
            c1.caption(f"└ No cumple: {restriccion}")
        for dato in resultado.falta_info:
            c1.caption(f"└ Falta info: {dato}")
        if not resultado.restricciones_violadas and c2.button("Adaptar CV", key=f"adaptar-{clave}"):
            _hacer_en_vivo(conversacion.adaptar_cv, vacante)
        with st.expander("Detalle y feedback"):
            if ev:
                st.write(ev.justificacion)
                if ev.fortalezas:
                    st.write("**Fortalezas:** " + " · ".join(f.texto for f in ev.fortalezas))
                if ev.gaps:
                    st.write("**Gaps:** " + " · ".join(g.texto for g in ev.gaps))
            for aviso in resultado.advertencias:
                st.caption(f"Aviso: {aviso}")
            if resultado.error:
                st.error(resultado.error)
            motivo = st.text_input("Motivo (opcional)", key=f"motivo-{clave}")
            f1, f2 = st.columns(2)
            if f1.button("👍 Me interesa", key=f"si-{clave}"):
                _hacer(conversacion.feedback, vacante, True, motivo)
            if f2.button("👎 No me interesa", key=f"no-{clave}"):
                _hacer(conversacion.feedback, vacante, False, motivo)


def mensaje_vacantes(mensaje: dict) -> None:
    datos = mensaje["datos"] or {}
    st.markdown(datos.get("encabezado") or mensaje["content"])
    for vacante_id in datos.get("ids", []):
        vacante = agente.repo.obtener_vacante(vacante_id)
        resultado = agente.repo.ultima_evaluacion(USUARIO, vacante_id)
        if vacante and resultado:
            tarjeta_vacante(vacante, resultado, f"{mensaje['id']}-{vacante_id}",
                            ya_vista=vacante_id in set(datos.get("reutilizadas", [])))
    if datos.get("descartadas"):
        with st.expander(f"▸ {len(datos['descartadas'])} descartadas (ver por qué)"):
            for d in datos["descartadas"]:
                st.write(f"- **{d['titulo']}**: {d['motivo']}")


def mensaje_propuesta(mensaje: dict) -> None:
    st.markdown(mensaje["content"])
    pendiente = conversacion.activo(mensaje)
    if pendiente is None:
        return
    if pendiente.get("error"):
        st.error(pendiente["error"])
    accion = ProposedAction(**pendiente["accion"])
    st.caption(accion.rationale)
    vacante = pendiente.get("vacante") or {}
    if vacante.get("url"):
        st.markdown(f"[Ver la vacante]({vacante['url']})")
    clave = f"{mensaje['id']}"
    comentario = st.text_input("Comentario (si rechazás)", key=f"com-{clave}")
    b1, b2 = st.columns(2)
    if b1.button("✅ Sí, adaptalo", key=f"ok-{clave}", type="primary"):
        _hacer_en_vivo(conversacion.responder, mensaje["datos"]["run_id"], pendiente, "approve", etiqueta="✅ Sí, adaptalo")
    if b2.button("✖️ No", key=f"no-{clave}"):
        _hacer_en_vivo(conversacion.responder, mensaje["datos"]["run_id"], pendiente, "reject",
               etiqueta="✖️ No" + (f": {comentario}" if comentario else ""), comment=comentario)


def mensaje_cv(mensaje: dict) -> None:
    st.markdown(mensaje["content"])
    pendiente = conversacion.activo(mensaje)
    if pendiente is None:
        st.caption("(versión ya revisada)")
        return
    run_id, clave = mensaje["datos"]["run_id"], f"{mensaje['id']}"
    contenido = pendiente["accion"]["args"]["contenido"]
    if pendiente.get("error"):
        st.error(pendiente["error"])
    st.caption("Es un documento nuevo para esta vacante: tu perfil y tu CV original no cambian.")
    for aviso in pendiente.get("advertencias", []) + pendiente.get("problemas_pendientes", []):
        st.warning(aviso)
    for sugerencia in pendiente.get("sugerencias", []):
        st.info(f"💡 {sugerencia}")
    if pendiente.get("diff"):
        with st.expander("Qué cambiaste en la última edición"):
            st.code(pendiente["diff"], language="diff")

    if st.session_state.get("editando") == clave:
        st.caption("`#` nombre · `##` sección · `###` cargo · `-` punto de una lista")
        editado = st.text_area("Editá tu CV", contenido, height=480, key=f"txt-{clave}")
        e1, e2 = st.columns(2)
        if e1.button("Guardar edición", key=f"save-{clave}", type="primary"):
            st.session_state.pop("editando", None)
            _hacer_en_vivo(conversacion.responder, run_id, pendiente, "edit", etiqueta="✏️ Edité el CV",
                   edited_args={"contenido": editado})
        if e2.button("Cancelar", key=f"cancel-{clave}"):
            st.session_state.pop("editando", None)
            st.rerun()
        return

    with st.container(border=True):
        st.markdown(contenido)
    b1, b2, b3 = st.columns(3)
    if b1.button("✅ Aceptar", key=f"acc-{clave}", type="primary"):
        _hacer_en_vivo(conversacion.responder, run_id, pendiente, "approve", etiqueta="✅ Acepto el CV")
    if b2.button("✏️ Editar", key=f"edit-{clave}"):
        st.session_state["editando"] = clave
        st.rerun()
    if b3.button("🗑️ Descartar", key=f"desc-{clave}"):
        _hacer_en_vivo(conversacion.responder, run_id, pendiente, "reject", etiqueta="🗑️ Descarto el CV")


def botones_descarga(vacante_id: str, clave: str) -> None:
    cv = agente.repo.ultimo_cv(USUARIO, vacante_id, estado="final")
    vacante = agente.repo.obtener_vacante(vacante_id)
    if cv is None:
        return
    nombre = f"CV_{(vacante.empresa if vacante else vacante_id)}".replace(" ", "_")[:60]
    d1, d2, d3 = st.columns(3)
    d1.download_button("⬇️ Descargar PDF", cv_a_pdf(cv.contenido, titulo=nombre), file_name=f"{nombre}.pdf",
                       mime="application/pdf", key=f"pdf-{clave}")
    d2.download_button("⬇️ Markdown", cv.contenido, file_name=f"{nombre}.md", key=f"md-{clave}")
    if vacante and vacante.url:
        d3.markdown(f"[Postularme en la vacante ↗]({vacante.url})")


def mensaje_pregunta(mensaje: dict) -> None:
    st.markdown(f"🧠 {mensaje['content']}")
    if conversacion.respondida(mensaje):
        return
    p1, p2 = st.columns(2)
    if p1.button("Sí, de ahora en más", key=f"pref-si-{mensaje['id']}", type="primary"):
        _hacer(conversacion.responder_preferencia, mensaje, True)
    if p2.button("No, fue solo esta vez", key=f"pref-no-{mensaje['id']}"):
        _hacer(conversacion.responder_preferencia, mensaje, False)


def mostrar_mensajes() -> None:
    if error := st.session_state.pop("error", None):
        st.error(error)
    mensajes = [m for m in conversacion.mensajes() if m["tipo"] != "respondida"]
    ultimo_borrador = max((m["id"] for m in mensajes if m["tipo"] == "perfil_borrador"), default=None)

    if perfil is None and ultimo_borrador is None:
        with st.chat_message("assistant"):
            st.markdown("¡Hola! Soy Scout: busco vacantes, las evalúo contra tu perfil y te adapto el CV. "
                        "**Nunca me postulo por vos.**\n\nPara empezar, **adjuntá tu CV** (PDF o DOCX) con el 📎 "
                        "de abajo. Antes de mandarlo a Gemini oculto tus datos personales (DNI, teléfono, "
                        "email, dirección).")
            if not modo_vivo and st.button("Usar el perfil de ejemplo (demo)"):
                _hacer(conversacion._borrador, perfil_demo(),
                       "Este es el perfil de ejemplo de la demo: revisalo y confirmá.")
    elif not mensajes:
        with st.chat_message("assistant"):
            st.markdown(f"¡Hola{', ' + perfil.nombre.split()[0] if perfil.nombre else ''}! Contame qué buscás: "
                        "*buscame algo de atención al cliente remoto*, *¿hay vacantes de backend?*…")

    for mensaje in mensajes:
        with st.chat_message("user" if mensaje["role"] == "user" else "assistant"):
            if mensaje["tipo"] == "perfil_borrador":
                mensaje_perfil(mensaje, vigente=mensaje["id"] == ultimo_borrador)
                continue
            {"vacantes": mensaje_vacantes, "propuesta": mensaje_propuesta, "cv": mensaje_cv,
             "pregunta_preferencia": mensaje_pregunta}.get(mensaje["tipo"], lambda m: st.markdown(m["content"]))(mensaje)
            if mensaje["tipo"] == "cv_final":
                botones_descarga(mensaje["datos"]["vacante_id"], f"{mensaje['id']}")


def entrada_del_chat() -> None:
    entrada = st.chat_input("Escribí o adjuntá tu CV con el 📎", accept_file=True, file_type=["pdf", "docx"])
    if entrada:
        archivos = list(entrada.files or [])
        if archivos:
            _hacer(conversacion.cargar_cv, archivos[0].name, archivos[0].getvalue())
        elif entrada.text:
            _hacer_en_vivo(conversacion.pedir, entrada.text)


# ---------------------------------------------------------------------------
# Panel "🔍 Qué está haciendo Scout" (scout/inspeccion.py)
# ---------------------------------------------------------------------------

def panel_inspeccion() -> None:
    st.markdown("#### 🔍 Qué está haciendo Scout")
    run_id = inspeccion.ultimo_run(agente.repo, USUARIO, conv_id)
    st.caption("Último pedido de esta conversación. Se actualiza después de cada acción tuya; "
               "mientras Scout trabaja, el progreso se ve en vivo en el chat.")
    if run_id is None:
        st.info("Todavía no hay pedidos en esta conversación.")
    else:
        eventos = inspeccion.eventos_del_run(agente.traces, run_id)
        traza, estado, contexto, memoria = st.tabs(["Traza", "State", "Contexto", "Memoria"])
        with traza:
            st.caption(f"Event log del pedido `{run_id}` ({len(eventos)} eventos)")
            st.dataframe(inspeccion.traza_legible(eventos), hide_index=True, width="stretch")
        with estado:
            resumen = inspeccion.estado_legible(agente.estado(run_id),
                                                input_usd_per_million=agente.settings.input_usd_per_million,
                                                output_usd_per_million=agente.settings.output_usd_per_million)
            st.caption(f"Checkpoint del thread `{agente.repo.thread_de(run_id)}`")
            m1, m2, m3 = st.columns(3)
            m1.metric("Pasos", resumen["pasos"])
            m2.metric("Tools", resumen["tool_calls"])
            m3.metric("Costo USD", f"{resumen['costo_usd']:.4f}")
            st.write(f"**Próximo nodo:** `{resumen['proximo_nodo']}`"
                     + (f" — esperando {resumen['esperando']}" if resumen["esperando"] else ""))
            if resumen["accion_pendiente"]:
                st.write("**Acción pendiente:**")
                st.json(resumen["accion_pendiente"])
            st.write("**Observaciones en el state:**")
            for observacion in resumen["observaciones"]:
                st.caption(f"• {observacion}")
        with contexto:
            ultimo = inspeccion.contexto_del_ultimo_paso(eventos)
            if ultimo:
                st.caption(f"Lo que leyó el agente en el paso {ultimo['paso']}: "
                           f"{ultimo['usados']} de {ultimo['presupuesto']} tokens")
                st.dataframe(ultimo["secciones"], hide_index=True, width="stretch")
                if ultimo["descartadas"]:
                    st.warning("Descartadas por presupuesto: " + ", ".join(ultimo["descartadas"]))
        with memoria:
            st.caption("Memoria persistente (compartida entre conversaciones). El contacto no se muestra.")
            st.dataframe(inspeccion.memoria_legible(agente.memory), hide_index=True, width="stretch")
    if run_id is None:
        st.caption("Memoria persistente (compartida entre conversaciones):")
        st.dataframe(inspeccion.memoria_legible(agente.memory), hide_index=True, width="stretch")


# ---------------------------------------------------------------------------
# Página: conversaciones en la barra lateral; un chat por conversación
# ---------------------------------------------------------------------------

agente.repo.migrar_sin_conversacion(USUARIO)
conversaciones = agente.repo.listar_conversaciones(USUARIO)
ids = [c["conv_id"] for c in conversaciones]
if st.session_state.get("conv_id") not in ids:
    st.session_state["conv_id"] = ids[0] if ids else agente.repo.crear_conversacion(USUARIO)
    conversaciones = conversaciones or agente.repo.listar_conversaciones(USUARIO)
conv_id = st.session_state["conv_id"]

conversacion = Conversacion(agente, conv_id)
conversacion.sincronizar_pendientes()

with st.sidebar:
    st.divider()
    if st.button("➕ Nueva conversación", width="stretch"):
        st.session_state["conv_id"] = agente.repo.crear_conversacion(USUARIO)
        st.rerun()
    st.caption("Conversaciones · tu perfil y tus CVs se comparten entre todas")
    for c in conversaciones:
        pausas = len(agente.pendientes(conversacion_id=c["conv_id"])) if perfil else 0
        etiqueta = ("⏸ " if pausas else "💬 ") + (c["titulo"] or "Conversación nueva")
        if c["conv_id"] == conv_id:
            st.markdown(f"**▸ {etiqueta}**")
        elif st.button(etiqueta, key=f"conv-{c['conv_id']}", width="stretch"):
            st.session_state["conv_id"] = c["conv_id"]
            st.session_state.pop("editando", None)
            st.rerun()
    if len(conversaciones) > 1 and st.checkbox("Borrar esta conversación", key="borrar_conv") \
            and st.button("🗑️ Confirmar borrado"):
        agente.repo.borrar_conversacion(USUARIO, conv_id)
        st.session_state.pop("conv_id", None)
        st.rerun()

    if perfil is not None:
        st.divider()
        if st.button("👤 Ver o editar mi perfil"):
            _hacer(conversacion.editar_perfil)
        st.caption("Para actualizar tu CV, adjuntalo en el chat con el 📎.")
        finales = agente.repo.cvs_finales(USUARIO)
        with st.expander(f"📄 Mis CVs ({len(finales)})"):
            for cv in finales or []:
                vacante = agente.repo.obtener_vacante(cv.vacante_id)
                st.write(f"**{vacante.titulo} · {vacante.empresa}**" if vacante else cv.vacante_id)
                botones_descarga(cv.vacante_id, f"lateral-{cv.vacante_id}")
            if not finales:
                st.caption("Cuando aceptes un CV adaptado, aparece acá.")
        with st.expander("➕ Pegar una vacante"):
            texto = st.text_area("Texto de la vacante", height=140, key="texto_manual")
            url = st.text_input("Link (opcional)", key="url_manual")
            if st.button("Registrar y evaluar"):
                _hacer(conversacion.pegar_vacante, texto, url or None)
    st.divider()
    ver_panel = st.toggle("🔍 Qué está haciendo Scout", key="ver_panel")

if ver_panel:
    columna_chat, columna_panel = st.columns([2, 1], gap="large")
    with columna_chat:
        mostrar_mensajes()
    with columna_panel:
        panel_inspeccion()
else:
    mostrar_mensajes()
entrada_del_chat()
