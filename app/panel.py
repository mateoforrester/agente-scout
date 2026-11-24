"""Panel "Actividad del agente": qué está haciendo Scout, en vivo.

Toma como referencia el laboratorio de la Clase 13 (grafo con colores, "decidido por", chips de
clases, traza "quién decidió, qué ejecutó, qué devolvió") y el panel de actividad de la demo
GIntegraIA (estado arriba, llamadas al modelo con tokens y ms, pedidos). **Solo observa**: todo
sale de la API (la traza y el checkpoint del backend); la interfaz no decide ni calcula nada del
agente, y no importa `scout` (C14).

Uso: `Panel(arquitectura, datos).dibujar()` deja espacios reservados; mientras el agente trabaja,
`empezar()` y `actualizar(evento)` los van actualizando con los eventos SSE de la API.
"""

from __future__ import annotations

from html import escape

import streamlit as st

import formato
from estilo import COLORES, LEYENDA
from grafo_dot import construir_dot

PESTANAS = ["Traza", "Modelo", "Pedidos", "State", "Contexto", "Memoria", "Nodo"]
_COLOR_PUNTO = {"trabajando": COLORES["corriendo"][1], "esperando": COLORES["esperando"][1],
                "terminado": COLORES["hecho"][1], "error": COLORES["error"][1], "vacio": COLORES["sin_ejecutar"][1]}
# Mientras trabaja se ven las últimas líneas (la traza no crece sin fin); al terminar queda completa.
_MAX_LINEAS_EN_VIVO = 14


def _linea_traza(instante: str | None, actor: str, detalle: str, nivel: str = "info") -> str:
    clase = nivel if nivel in ("ok", "error", "pausa") else ""
    return (f'<div class="linea"><span class="hora">{escape(formato.hora(instante))}</span>'
            f'<span class="actor">{escape(actor)}</span><span class="{clase}">{escape(detalle)}</span></div>')


class Panel:
    def __init__(self, arquitectura: dict, datos: dict):
        self.arquitectura = arquitectura
        self.datos = datos
        self.clases = list(datos.get("clases") or {})

    # -- dibujo inicial (estado final del último pedido, igual al que se ve al recargar) -----

    def dibujar(self) -> None:
        st.markdown("#### Actividad del agente")
        self.ph_estado = st.empty()
        self.ph_decidido = st.empty()
        self.ph_grafo = st.empty()
        st.markdown(self._leyenda(), unsafe_allow_html=True)
        self.ph_chips = st.empty()
        pestanas = st.tabs(PESTANAS)
        with pestanas[0]:
            self.ph_traza = st.empty()
        self._final()
        with pestanas[1]:
            self._modelo()
        with pestanas[2]:
            self._pedidos()
        with pestanas[3]:
            self._state()
        with pestanas[4]:
            self._contexto()
        with pestanas[5]:
            self._memoria()
        with pestanas[6]:
            self._nodo()

    def _final(self) -> None:
        datos = self.datos
        resumen = datos.get("resumen")
        if resumen is None:
            self._estado("vacio", "Todavía no le pediste nada al agente. La carga del CV y lo demás está en la traza."
                         if datos.get("fuera_del_agente") else "Todavía no hay pedidos en esta conversación.")
        else:
            partes = [formato.cantidad(resumen["llamadas_modelo"], "decisión del agente", "decisiones del agente"),
                      formato.cantidad(resumen["tools"], "tool", "tools"),
                      formato.cantidad(resumen["pausas"], "pausa", "pausas"),
                      formato.usd(resumen.get("costo_usd")), formato.segundos(resumen.get("segundos"))]
            if resumen["estado"] == "esperando":
                self._estado("esperando", "Esperando tu decisión · " + " · ".join(partes))
            elif resumen["estado"] == "terminado":
                self._estado("terminado", "Último pedido terminado · " + " · ".join(partes))
            else:
                self._estado("error", "El último pedido quedó a mitad · " + " · ".join(partes))
        self._decidido(datos.get("decidido_por") or [])
        self._grafo(datos["grafo"]["nodos"], datos["grafo"]["aristas"])
        self._chips(resumen or {}, datos.get("clases") or {})
        self._traza_final(datos.get("traza") or [], datos.get("fuera_del_agente") or [])

    # -- piezas ----------------------------------------------------------------------------

    def _estado(self, tipo: str, texto: str) -> None:
        vivo = " vivo" if tipo == "trabajando" else ""
        self.ph_estado.markdown(
            f'<div class="sc-estado"><span class="sc-punto{vivo}" style="background:{_COLOR_PUNTO[tipo]}"></span>'
            f'<span>{escape(texto)}</span></div>', unsafe_allow_html=True)

    def _decidido(self, lineas: list[dict]) -> None:
        if not lineas:
            self.ph_decidido.empty()
            return
        recientes = lineas[-4:]
        partes = " → ".join(f'<span class="sc-quien">{escape(l["quien"])}</span> {escape(l["que"])}' for l in recientes)
        self.ph_decidido.markdown(f'<div class="sc-decidido">Decidido por: {partes}</div>', unsafe_allow_html=True)

    def _grafo(self, estado_nodos: dict, aristas: list) -> None:
        dot = construir_dot(self.arquitectura, estado_nodos, aristas, st.session_state.get("nodo_sel"))
        self.ph_grafo.graphviz_chart(dot, width="stretch")

    @staticmethod
    def _leyenda() -> str:
        items = "".join(
            f'<span><i class="sc-cuadro" style="background:{COLORES[e][0]};border-color:{COLORES[e][1]}"></i>{t}</span>'
            for e, t in LEYENDA)
        return f'<div class="sc-leyenda">{items}<span>· los eventos vienen del backend</span></div>'

    def _chips(self, resumen: dict, clases: dict) -> None:
        contadores = [(resumen.get("llamadas_modelo", 0), "decisión del agente", "decisiones del agente"),
                      (resumen.get("tools", 0), "tool", "tools"), (resumen.get("pausas", 0), "pausa", "pausas")]
        html = "".join(f'<span class="sc-chip"><b>{n}</b> {uno if n == 1 else varios}</span>'
                       for n, uno, varios in contadores)
        html += f'<span class="sc-chip"><b>{escape(formato.usd(resumen.get("costo_usd")))}</b></span>'
        html += "".join(f'<span class="sc-chip clase{" activa" if activa else ""}">{escape(c)}</span>'
                        for c, activa in clases.items())
        self.ph_chips.markdown(f'<div class="sc-chips">{html}</div>', unsafe_allow_html=True)

    def _traza_final(self, filas: list[dict], fuera: list[dict] | None = None) -> None:
        with self.ph_traza.container(height=380, border=False, key="sc_traza"):
            if not filas and not fuera:
                st.caption("Acá aparece, paso a paso, quién decidió, qué se ejecutó y qué devolvió.")
                return
            if filas:
                st.caption("Último pedido al agente")
                self._filas_de_traza(filas)
            if fuera:
                # Lo que usa el modelo sin pasar por el grafo: también se ve y también cuesta.
                st.caption("Fuera del agente: carga del CV, perfil y vacantes pegadas")
                self._filas_de_traza(fuera)

    @staticmethod
    def _filas_de_traza(filas: list[dict]) -> None:
        bloque: list[str] = []
        for fila in filas:
            if fila.get("datos"):  # con argumentos o resultado: desplegable (▸), nunca JSON a la vista
                if bloque:
                    st.markdown(f'<div class="sc-traza">{"".join(bloque)}</div>', unsafe_allow_html=True)
                    bloque = []
                with st.expander(f'{formato.hora(fila.get("instante"))}  {fila["actor"]} · {fila["detalle"]}'):
                    st.json(fila["datos"], expanded=False)
            else:
                bloque.append(_linea_traza(fila.get("instante"), fila["actor"], fila["detalle"], fila["nivel"]))
        if bloque:
            st.markdown(f'<div class="sc-traza">{"".join(bloque)}</div>', unsafe_allow_html=True)

    def _modelo(self) -> None:
        llamadas = self.datos.get("modelo") or []
        if not llamadas:
            st.caption("Cada vez que el modelo elige la próxima tool aparece acá, con sus tokens y su tiempo.")
            return
        st.dataframe([{"paso": l["paso"], "modelo": l["modelo"], "eligió": l["eligio"],
                       "tokens": f'{formato.tokens(l["tokens_entrada"])} → {formato.tokens(l["tokens_salida"])}',
                       "tiempo": formato.ms(l["ms"])} for l in llamadas], hide_index=True, width="stretch")
        st.caption("Las tools que también usan el modelo (evaluar y adaptar el CV) informan sus tokens en la traza.")

    def _pedidos(self) -> None:
        pedidos = self.datos.get("pedidos") or []
        if not pedidos:
            st.caption("Los pedidos de esta conversación, con lo que costó cada uno.")
            return
        st.caption("Incluye lo que usa el modelo fuera del agente (carga del CV, vacantes pegadas): "
                   "el total es el mismo que el de la barra lateral.")
        st.dataframe([{"hora": formato.hora(p.get("created_at")), "pedido": p["objetivo"],
                       "cómo terminó": p.get("stop_reason") or "–",
                       "tokens": formato.tokens((p.get("input_tokens") or 0) + (p.get("output_tokens") or 0)),
                       "costo": formato.usd(p.get("costo_usd"))} for p in pedidos], hide_index=True, width="stretch")

    def _state(self) -> None:
        resumen = self.datos.get("estado")
        if not resumen:
            st.caption("El checkpoint del pedido (dónde quedó y qué espera) aparece acá.")
            return
        st.caption(f'Checkpoint del thread `{self.datos.get("thread_id")}`')
        st.write(f'**Próximo nodo:** `{resumen["proximo_nodo"]}`'
                 + (f' — esperando {resumen["esperando"]}' if resumen.get("esperando") else ""))
        if resumen.get("accion_pendiente"):
            st.write("**Acción pendiente:**")
            st.json(resumen["accion_pendiente"], expanded=False)
        st.write("**Observaciones en el state:**")
        for observacion in resumen.get("observaciones", []):
            st.caption(f"• {observacion}")

    def _contexto(self) -> None:
        ultimo = self.datos.get("contexto")
        if not ultimo:
            st.caption("Qué leyó el agente en su última decisión, sección por sección.")
            return
        st.caption(f'Paso {ultimo["paso"]}: {ultimo["usados"]} de {ultimo["presupuesto"]} tokens')
        st.dataframe(ultimo["secciones"], hide_index=True, width="stretch")
        if ultimo.get("descartadas"):
            st.warning("Descartadas por presupuesto: " + ", ".join(ultimo["descartadas"]))

    def _memoria(self) -> None:
        st.caption("Memoria persistente (compartida entre conversaciones). El contacto no se muestra.")
        st.dataframe(self.datos.get("memoria") or [], hide_index=True, width="stretch")

    def _nodo(self) -> None:
        nodos = self.arquitectura.get("nodos", [])
        if not nodos:
            return
        elegido = st.selectbox("Elegí un nodo del grafo", nodos, key="nodo_sel")
        ficha = (self.arquitectura.get("nodos_info") or {}).get(elegido) or {}
        estado = self.datos["grafo"]["nodos"].get(elegido, "sin_ejecutar").replace("_", " ")
        campos = [("Qué hace", ficha.get("que_hace")), ("Quién decide", ficha.get("decide")),
                  ("Dónde está", ficha.get("archivo")), ("De qué clase sale", ficha.get("clase")),
                  ("En este pedido", estado)]
        html = "".join(f"<dt>{t}</dt><dd>{escape(v)}</dd>" for t, v in campos if v)
        st.markdown(f'<dl class="sc-ficha">{html}</dl>', unsafe_allow_html=True)

    # -- en vivo (eventos SSE de la API mientras el agente trabaja) ----------------------------

    def empezar(self, objetivo: str) -> None:
        self.vivo_nodos: dict[str, str] = {}
        self.vivo_aristas: list[list[str]] = []
        self.vivo_anterior: str | None = None
        self.vivo_resumen = {"llamadas_modelo": 0, "tools": 0, "pausas": 0, "costo_usd": None}
        self.vivo_clases = {c: c.startswith("C14") for c in self.clases}
        self.vivo_decidido: list[dict] = []
        self.vivo_lineas: list[str] = []
        self._estado("trabajando", f"Trabajando: {objetivo[:80]}")
        self._decidido([])
        self._grafo({}, [])
        self._chips(self.vivo_resumen, self.vivo_clases)
        self.ph_traza.markdown('<div class="sc-traza"></div>', unsafe_allow_html=True)

    def _activar(self, prefijo: str) -> None:
        for clase in self.vivo_clases:
            if clase.startswith(prefijo):
                self.vivo_clases[clase] = True

    def actualizar(self, evento: dict) -> None:
        tipo, cuando = evento.get("tipo"), evento.get("hora")
        if tipo == "progreso":
            self._estado("trabajando", f'Trabajando: {evento.get("mensaje", "")}…')
            return
        if tipo == "nodo":
            nodo, estado = evento["nodo"], evento["estado"]
            if estado == "corriendo":
                if self.vivo_anterior and self.vivo_anterior != nodo and [self.vivo_anterior, nodo] not in self.vivo_aristas:
                    self.vivo_aristas.append([self.vivo_anterior, nodo])
                self.vivo_anterior = nodo
            if estado == "esperando":
                self.vivo_resumen["pausas"] += 1
                self._activar("C11")
                self.vivo_decidido.append({"quien": "vos", "que": "tiene que decidir (pausa)"})
                self._decidido(self.vivo_decidido)
            self.vivo_nodos[nodo] = estado
            self._grafo(self.vivo_nodos, self.vivo_aristas)
            texto = {"corriendo": "empezó", "hecho": "terminó", "esperando": "esperando tu decisión",
                     "error": "falló"}.get(estado, estado)
            nivel = {"hecho": "ok", "esperando": "pausa", "error": "error"}.get(estado, "info")
            self._agregar_linea(cuando, nodo, texto, nivel)
        elif tipo == "skill":
            self._activar("C10")
            self.vivo_decidido.append({"quien": "código", "que": f'eligió la skill {evento["skill"]} v{evento["version"]}'})
            self._decidido(self.vivo_decidido)
            self._agregar_linea(cuando, "código", f'eligió la skill {evento["skill"]} v{evento["version"]} '
                                                   f'({evento.get("motivo")})')
        elif tipo == "modelo":
            self.vivo_resumen["llamadas_modelo"] += 1
            eligio = evento.get("tool") or "responder y terminar"
            self.vivo_decidido.append({"quien": "modelo" if evento.get("decidido_por") == "modelo" else "guion",
                                       "que": f"eligió {eligio}"})
            self._decidido(self.vivo_decidido)
            detalle = f'consulta #{evento.get("paso")} → {eligio}'
            if evento.get("tokens_entrada") or evento.get("tokens_salida"):
                detalle += (f' · {formato.tokens(evento.get("tokens_entrada"))}→'
                            f'{formato.tokens(evento.get("tokens_salida"))} tokens')
            detalle += f' · {formato.ms(evento.get("ms"))}'
            self._agregar_linea(cuando, evento.get("modelo") or "modelo", detalle)
        elif tipo == "tool":
            self._activar("C9")
            if evento.get("clase") in self.vivo_clases:  # el backend dice qué clase muestra esa tool
                self.vivo_clases[evento["clase"]] = True
            if evento.get("fase") == "inicio":
                self._agregar_linea(cuando, evento["tool"], "llamada")
            else:
                self.vivo_resumen["tools"] += 1
                ok = evento.get("ok")
                detalle = ("devolvió ok: " if ok else "falló: ") + str(evento.get("resumen") or evento.get("error_code"))
                if evento.get("ms") is not None:
                    detalle += f' · {formato.ms(evento["ms"])}'
                self._agregar_linea(cuando, evento["tool"], detalle, "ok" if ok else "error")
        else:
            return
        self._chips(self.vivo_resumen, self.vivo_clases)

    def _agregar_linea(self, instante: str | None, actor: str, detalle: str, nivel: str = "info") -> None:
        self.vivo_lineas.append(_linea_traza(instante, actor, detalle, nivel))
        visibles = "".join(self.vivo_lineas[-_MAX_LINEAS_EN_VIVO:])
        self.ph_traza.markdown(f'<div class="sc-traza">{visibles}</div>', unsafe_allow_html=True)
