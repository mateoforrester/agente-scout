"""Conversación única: todo lo que hace Scout aparece como mensajes del chat.

La interfaz es un solo chat. Cada acción del usuario (escribir, aprobar, editar, aceptar, dar
feedback, pegar una vacante) termina en mensajes nuevos del historial, con un `tipo` que le dice
a la UI cómo dibujarlos:

| tipo | Qué muestra |
|---|---|
| `texto` | Un mensaje común |
| `vacantes` | Tarjetas de las vacantes evaluadas (con feedback y "Adaptar CV"), las descartadas y cuántas quedan por evaluar |
| `propuesta` | HITL 1: "¿Te adapto el CV para…?" con aprobar / rechazar |
| `cv` | HITL 2: preview del CV con avisos, sugerencias, diff y aceptar / editar / descartar |
| `cv_final` | El CV aceptado, para descargar en PDF |
| `pregunta_preferencia` | "¿Evito vacantes híbridas de ahora en más?" |
| `perfil_borrador` | Lo que Scout entendió del CV, en un formulario para revisar y confirmar |

El `content` de cada mensaje es texto legible: es lo que el agente ve como conversación previa,
así entiende "sí, adaptame el CV para esa". Lo que el agente hizo se lee de la traza
del run (el event log): no se duplica estado.

Lo que pasa **por fuera del agente** (leer el CV, confirmar el perfil, pegar una vacante) también
queda en la traza, como una "operación" con su propio id, sus tokens y su costo (`_operacion`).
Solo números y resultados: nunca el texto del CV, de la vacante ni datos personales.
"""

from __future__ import annotations

from pathlib import Path
import tempfile
import time
from typing import Any, Callable
import uuid

from .agent import ScoutAgent
from .feedback import PreferenciaPropuesta, confirmar_preferencia, proponer_preferencia
from .agent.hitl import HumanDecision, ProposedAction, decision_for
from .llm.errors import LLMError, mensaje_para_el_usuario
from .llm.providers import correr_async
from .observability import costo_usd
from .cv.pii import NOMBRES
from .cv.onboarding import CVIlegibleError, diferencias_de_perfil, extraer_perfil, leer_cv
from .schemas import Feedback, Perfil, Preferencias, Vacante
from .tools import ExecutionContext, ToolCall, ToolPolicy
from .vacante_manual import extraer_vacante_con_uso


def _cantidad(n: int, singular: str, plural: str) -> str:
    return f"{n} {singular if n == 1 else plural}"


def _ms_desde(inicio: float) -> int:
    return round((time.perf_counter() - inicio) * 1000)


def encontradas_en_la_busqueda(eventos: list[dict]) -> int | None:
    """Cuántas vacantes trajo la última búsqueda del pedido (elegidas, en espera y descartadas)."""
    total = None
    for evento in eventos:
        payload = evento["payload"]
        if evento["event"] == "observation" and payload.get("tool") == "buscar_vacantes" and payload.get("ok"):
            metadata = payload.get("metadata") or {}
            total = (len(metadata.get("vacante_ids") or []) + len(metadata.get("pendientes_ids") or [])
                     + len(metadata.get("descartadas") or []))
    return total


def pendientes_de_la_busqueda(eventos: list[dict]) -> list[str] | None:
    """Las vacantes de la última búsqueda del pedido que quedaron por evaluar.

    Son las que la búsqueda eligió (`vacante_ids`) y las que no entraron en el lote de 10
    (`pendientes_ids`), menos las que el agente evaluó en el mismo pedido: así ninguna se pierde
    aunque una evaluación haya quedado incompleta. Devuelve `None` si el pedido no buscó (por
    ejemplo, "evaluá las que faltan"): ahí valen las de la búsqueda anterior.
    """
    pendientes: list[str] | None = None
    evaluadas: set[str] = set()
    for evento in eventos:
        payload = evento["payload"]
        if evento["event"] != "observation":
            continue
        metadata = payload.get("metadata") or {}
        if payload.get("tool") == "buscar_vacantes":
            pendientes = list(metadata.get("vacante_ids") or []) + list(metadata.get("pendientes_ids") or [])
        elif payload.get("tool") == "evaluar_fit":
            evaluadas.update(r["vacante_id"] for r in metadata.get("resultados", []))
    return None if pendientes is None else [vid for vid in pendientes if vid not in evaluadas]


def _conteo_del_perfil(perfil: Perfil) -> dict[str, int]:
    """Cuántos ítems tiene el perfil, sin su contenido (lo único del perfil que va a la traza)."""
    return {"habilidades": len(perfil.skills), "experiencias": len(perfil.experiencias),
            "educacion": len(perfil.educacion), "certificaciones": len(perfil.certificaciones),
            "idiomas": len(perfil.idiomas)}


class Conversacion:
    """Une el agente con el historial del chat."""

    def __init__(self, agente: ScoutAgent, conv_id: str | None = None):
        """Args:
            agente: El agente del usuario.
            conv_id: Conversación (sesión). El chat y los pedidos son de la conversación; perfil,
                preferencias, evaluaciones y CV son del usuario y se comparten.
        """
        self.agente = agente
        self.user_id = agente.user_id
        self.repo = agente.repo
        self.conv_id = conv_id

    # -- mensajes -------------------------------------------------------------

    def mensajes(self, *, limite: int = 60) -> list[dict]:
        return self.repo.historial(self.user_id, conv_id=self.conv_id, limite=limite)

    def _decir(self, content: str, *, role: str = "assistant", run_id: str | None = None,
               tipo: str = "texto", datos: dict | None = None) -> None:
        self.repo.guardar_mensaje(self.user_id, role, content, run_id=run_id, tipo=tipo, datos=datos,
                                  conv_id=self.conv_id)

    def _operacion(self, tipo: str, descripcion: str, evento: str, resultado: str, *, input_tokens: int = 0,
                   output_tokens: int = 0, **datos: Any) -> str:
        """Traza una operación fuera del agente y guarda su costo (se suma al de la conversación).

        El `op_id` hace de `run_id` en la traza: así "Borrar conversación" (menú ⋮) y "Borrar todo" se
        llevan también estos eventos. `datos` son solo conteos y resultados, nunca contenido.
        """
        settings = self.agente.settings
        costo = costo_usd(input_tokens, output_tokens, input_usd_per_million=settings.input_usd_per_million,
                          output_usd_per_million=settings.output_usd_per_million)
        op_id = f"op-{uuid.uuid4().hex[:12]}"
        self.agente.traces.append(run_id=op_id, session_id=self.conv_id or self.user_id, event=evento, payload={
            "resultado": resultado, "input_tokens": input_tokens, "output_tokens": output_tokens,
            "costo_usd": costo, **datos})
        self.repo.registrar_operacion(self.user_id, op_id, conv_id=self.conv_id, tipo=tipo, descripcion=descripcion,
                                      resultado=resultado, input_tokens=input_tokens, output_tokens=output_tokens,
                                      costo_usd=costo)
        return op_id


    def activo(self, mensaje: dict) -> dict | None:
        """La pausa que espera respuesta, si este mensaje es la propuesta o el CV vigente."""
        datos = mensaje.get("datos") or {}
        if mensaje["tipo"] not in {"propuesta", "cv"} or not datos.get("run_id"):
            return None
        pendiente = self.agente.pendiente(datos["run_id"])
        if pendiente is None:
            return None
        accion = pendiente["accion"]
        if accion["action_id"] == datos["action_id"] and accion["version"] == datos["version"]:
            return pendiente
        return None

    def sincronizar_pendientes(self) -> None:
        """Publica en el chat las pausas que no tienen su mensaje (p. ej. tras una caída de la app)."""
        publicadas = {
            ((m.get("datos") or {}).get("action_id"), (m.get("datos") or {}).get("version"))
            for m in self.mensajes(limite=200) if m["tipo"] in {"propuesta", "cv"}
        }
        for run_id, pendiente in self.agente.pendientes(conversacion_id=self.conv_id):
            accion = pendiente["accion"]
            if (accion["action_id"], accion["version"]) not in publicadas:
                from .agent.runner import RespuestaAgente
                self._publicar(RespuestaAgente(run_id=run_id, estado="esperando_decision", pendiente=pendiente),
                               desde=10**9)

    # -- perfil: CV adjunto → borrador → confirmación (Write Gate) ----------

    def cargar_cv(self, nombre: str, contenido: bytes) -> str:
        """CV adjunto en el chat: se lee, se ocultan los datos personales y se extrae un borrador.

        El borrador no se guarda en la memoria: se muestra como formulario en el chat y se
        persiste recién cuando el usuario lo confirma.

        Returns:
            Cómo terminó: "ok", "ilegible" (archivo sin texto) o "error" (el modelo no respondió).
        """
        self._decir(f"📎 {nombre}", role="user", tipo="decision")
        if self.conv_id:
            self.repo.titular_conversacion(self.conv_id, "Carga del CV")
        inicio = time.perf_counter()
        formato = Path(nombre).suffix.lower().lstrip(".")  # el nombre del archivo no se traza: suele tener el tuyo
        with tempfile.NamedTemporaryFile(suffix=Path(nombre).suffix.lower()) as tmp:
            tmp.write(contenido)
            tmp.flush()
            try:
                texto = leer_cv(tmp.name)
            except CVIlegibleError as exc:
                self._operacion("cv", "Carga del CV", "cv_procesado", "ilegible", formato=formato,
                                ms=_ms_desde(inicio))
                self._decir(str(exc))
                return "ilegible"
        provider = self.agente.provider
        try:
            resultado = correr_async(extraer_perfil(provider, texto), provider)
        except LLMError as exc:
            # Si Gemini no responde, el chat lo explica (y la API devuelve 503, no 500).
            self._operacion("cv", "Carga del CV", "cv_procesado", "error", formato=formato, ms=_ms_desde(inicio),
                            error_type=type(exc).__name__)
            self._decir(f"No pude leer tu CV con el modelo. {mensaje_para_el_usuario(exc)}")
            return "error"
        perfil = resultado.perfil
        self._operacion("cv", "Carga del CV", "cv_procesado", "ok", formato=formato, ms=_ms_desde(inicio),
                        input_tokens=resultado.input_tokens, output_tokens=resultado.output_tokens,
                        datos_ocultados=resultado.datos_personales_ocultados, **_conteo_del_perfil(perfil),
                        avisos=len(resultado.advertencias))
        ocultos = ", ".join(NOMBRES.get(k, k) for k in resultado.datos_personales_ocultados) or "ninguno"
        self._borrador(perfil, f"Leí tu CV. Antes de mandarlo a Gemini oculté estos datos personales: "
                       f"{ocultos}. Esto es lo que entendí: **revisalo, completá lo que falta y confirmá**.",
                       avisos=resultado.advertencias)
        return "ok"

    def editar_perfil(self, motivo: str | None = None) -> None:
        """Muestra el perfil confirmado como formulario en el chat (editar o reconfirmar preferencias)."""
        perfil = self.agente.memory.cargar_perfil()
        if perfil is not None:
            self._borrador(perfil, motivo or "Este es tu perfil. Cambiá lo que quieras y confirmá.", es_actual=True)

    def _borrador(self, perfil: Perfil, texto: str, *, avisos: list[str] | None = None, es_actual: bool = False) -> None:
        actual = self.agente.memory.cargar_perfil()
        cambios = diferencias_de_perfil(actual, perfil) if actual is not None and not es_actual else []
        self._decir(texto, tipo="perfil_borrador", datos={
            "perfil": perfil.model_dump(mode="json"), "avisos": avisos or [], "cambios": cambios,
            "hay_perfil": actual is not None, "es_actual": es_actual,
        })

    def confirmar_perfil(self, mensaje: dict, perfil: Perfil, preferencias: Preferencias) -> None:
        """El usuario confirmó el formulario: recién ahora se escribe en la memoria."""
        self.agente.memory.guardar_perfil(perfil)
        self.agente.memory.guardar_preferencias(preferencias)
        # Qué se escribió en la memoria, sin el contenido: cuántos ítems y qué preferencias se cargaron.
        es_edicion = bool((mensaje.get("datos") or {}).get("es_actual"))
        self._operacion("perfil", "Perfil confirmado", "perfil_confirmado", "ok",
                        desde="edicion" if es_edicion else "borrador", **_conteo_del_perfil(perfil),
                        preferencias=sorted(k for k, v in preferencias.model_dump(exclude_none=True).items() if v))
        self._decir("✅ Confirmé mi perfil", role="user", tipo="decision")
        self.repo.guardar_mensaje(self.user_id, "assistant", "", tipo="respondida", datos={"mensaje_id": mensaje["id"]},
                                  conv_id=self.conv_id)
        self._decir("¡Listo! Ya tengo tu perfil. Contame qué buscás: por ejemplo, *buscame algo de backend remoto*.")

    # -- lo que hace el usuario -------------------------------------------------

    def pedir(self, texto: str, *, al_progresar: Callable[[dict], None] | None = None):
        """Mensaje del usuario en el chat (el runner guarda el pedido y la respuesta de texto)."""
        if self.conv_id:
            self.repo.titular_conversacion(self.conv_id, texto)
        respuesta = self.agente.pedir(texto, conversacion_id=self.conv_id, al_progresar=al_progresar)
        if respuesta.stop_reason == "preferencias_vencidas":
            self.editar_perfil("Algunas preferencias vencieron: revisalas y confirmá para que pueda buscar.")
        self._publicar(respuesta, desde=0)
        return respuesta

    def responder(self, run_id: str, pendiente: dict, decision: str, *, etiqueta: str,
                  al_progresar: Callable[[dict], None] | None = None, **kwargs: Any):
        """Decisión del usuario sobre una pausa (aprobar, rechazar, editar, aceptar, descartar).

        Lo usan los botones del chat: la decisión se arma con la versión que el usuario está viendo.
        """
        humana = decision_for(ProposedAction(**pendiente["accion"]), decision, actor="usuario", **kwargs)
        return self.responder_decision(run_id, humana, etiqueta=etiqueta, al_progresar=al_progresar)

    def responder_decision(self, run_id: str, humana: HumanDecision, *, etiqueta: str,
                           al_progresar: Callable[[dict], None] | None = None):
        """Decisión ya armada (la usa la API): se reanuda con **esa** versión y hash, sin rearmarla.

        Así una aprobación vieja no se "actualiza" sola: la valida el grafo y, antes, el
        servicio de la API (409).
        """
        self._decir(etiqueta, role="user", run_id=run_id, tipo="decision")
        desde = len(self.agente.traces.read_all(run_id=run_id))
        respuesta = self.agente.responder(run_id, humana.model_dump(), al_progresar=al_progresar)
        self._publicar(respuesta, desde=desde)
        return respuesta

    def adaptar_cv(self, vacante: Vacante, *, al_progresar: Callable[[dict], None] | None = None):
        """Botón "Adaptar CV" de una tarjeta: pedido explícito, no se repregunta la intención."""
        self._decir(f"Adaptame el CV para {vacante.titulo} · {vacante.empresa}", role="user", tipo="decision")
        respuesta = self.agente.adaptar_cv(vacante.id, conversacion_id=self.conv_id, al_progresar=al_progresar)
        self._publicar(respuesta, desde=0)
        return respuesta

    def pegar_vacante(self, texto: str, url: str | None = None) -> Vacante | None:
        """Vacante pegada a mano: se registra, se evalúa y se muestra como tarjeta en el chat."""
        provider = self.agente.provider
        inicio = time.perf_counter()
        try:
            vacante, tokens_in, tokens_out = correr_async(extraer_vacante_con_uso(provider, texto, url=url), provider)
        except LLMError as exc:
            # Si Gemini no responde, el chat lo explica (y la API devuelve 503, no 500).
            self._operacion("vacante", "Vacante pegada", "vacante_pegada", "error", ms=_ms_desde(inicio),
                            error_type=type(exc).__name__)
            self._decir("Pegué una vacante", role="user", tipo="decision")
            self._decir(f"No pude leer la vacante con el modelo. {mensaje_para_el_usuario(exc)}")
            return None
        self.repo.guardar_vacante(vacante)
        self._decir(f"Pegué una vacante: {vacante.titulo}", role="user", tipo="decision")
        salida = self.agente.registry.run(ToolCall(tool_name="evaluar_fit", arguments={"vacante_ids": [vacante.id]}),
                                          context=ExecutionContext(user_id=self.user_id), policy=ToolPolicy())
        evaluacion = ((salida.metadata or {}).get("resultados") or [{}])[0]
        self._operacion(
            "vacante", f"Vacante pegada: {vacante.titulo}", "vacante_pegada", "ok" if salida.ok else "error_evaluacion",
            ms=_ms_desde(inicio), vacante_id=vacante.id,
            input_tokens=tokens_in + int(salida.metadata.get("input_tokens", 0) or 0),
            output_tokens=tokens_out + int(salida.metadata.get("output_tokens", 0) or 0),
            evaluacion={k: evaluacion.get(k) for k in ("status", "fit", "recomendacion", "reutilizada")})
        self._mensaje_de_vacantes([vacante.id], [], encabezado="La evalué contra tu perfil:")
        return vacante

    def feedback(self, vacante: Vacante, interes: bool, motivo: str | None) -> PreferenciaPropuesta | None:
        """👍 / 👎 sobre una vacante. Si el motivo es una regla general, se pregunta en el chat."""
        feedback = Feedback(vacante_id=vacante.id, interes=interes, motivo=motivo or None)
        self.repo.registrar_feedback(self.user_id, feedback)
        self._decir(("👍 Me interesa " if interes else "👎 No me interesa ") + f"{vacante.titulo}"
                    + (f": {motivo}" if motivo else ""), role="user", tipo="decision")
        evaluacion = self.repo.ultima_evaluacion(self.user_id, vacante.id)
        sector = evaluacion.evaluacion.sector if evaluacion and evaluacion.evaluacion else None
        propuesta = proponer_preferencia(feedback, vacante, self.agente.memory.cargar_preferencias(), sector=sector)
        # El motivo es texto libre del usuario: a la traza va solo si lo hubo, no qué dice.
        self._operacion("feedback", "Feedback", "feedback", "ok", vacante_id=vacante.id, interes=interes,
                        con_motivo=bool(motivo))
        if propuesta:
            self._operacion("preferencia", "Preferencia propuesta", "preference_proposed", "ok",
                            campo=propuesta.campo)
            self._decir(propuesta.pregunta, tipo="pregunta_preferencia", datos=propuesta.model_dump())
        else:
            self._decir("¡Gracias! Lo tengo en cuenta." + ("" if interes else " No te la vuelvo a proponer."))
        return propuesta

    def responder_preferencia(self, mensaje: dict, acepta: bool) -> None:
        propuesta = PreferenciaPropuesta(**mensaje["datos"])
        self._decir("Sí, de ahora en más" if acepta else "No, fue solo esta vez", role="user", tipo="decision")
        if acepta:
            confirmar_preferencia(self.agente.memory, propuesta)
            self._decir("Guardé la preferencia: la voy a tener en cuenta en las próximas búsquedas.")
        # Solo el campo (modalidad, sector…): el valor puede ser algo personal, como el sueldo.
        self._operacion("preferencia", "Preferencia guardada" if acepta else "Preferencia no guardada",
                        "preference_saved" if acepta else "preference_declined", "ok", campo=propuesta.campo)
        # El mensaje queda respondido: se marca para no volver a mostrar los botones.
        self.repo.guardar_mensaje(self.user_id, "assistant", "", tipo="respondida", datos={"mensaje_id": mensaje["id"]},
                                  conv_id=self.conv_id)

    def respondida(self, mensaje: dict) -> bool:
        return any(m["tipo"] == "respondida" and (m.get("datos") or {}).get("mensaje_id") == mensaje["id"]
                   for m in self.mensajes(limite=200))

    # -- lo que hizo el agente, como mensajes -------------------------------------

    def _publicar(self, respuesta, *, desde: int) -> None:
        eventos = self.agente.traces.read_all(run_id=respuesta.run_id)[desde:]
        evaluadas: list[str] = []
        reutilizadas: set[str] = set()
        descartadas: list[dict] = []
        for evento in eventos:
            payload = evento["payload"]
            if evento["event"] == "observation" and payload.get("tool") == "evaluar_fit":
                for r in payload.get("metadata", {}).get("resultados", []):
                    if r["vacante_id"] not in evaluadas:
                        evaluadas.append(r["vacante_id"])
                    if r.get("reutilizada"):
                        reutilizadas.add(r["vacante_id"])
                    else:
                        reutilizadas.discard(r["vacante_id"])
            if evento["event"] == "observation" and payload.get("tool") == "buscar_vacantes":
                descartadas = payload.get("metadata", {}).get("descartadas", [])
        if evaluadas or descartadas:
            de_esta_busqueda = pendientes_de_la_busqueda(eventos)
            # Sin búsqueda en este pedido ("evaluá las que faltan"): siguen valiendo las de la anterior,
            # menos las que se acaban de evaluar.
            pendientes = (self.agente.sin_evaluar(de_esta_busqueda) if de_esta_busqueda is not None
                          else self.agente.pendientes_de_la_conversacion(self.conv_id))
            self._mensaje_de_vacantes(evaluadas, descartadas, run_id=respuesta.run_id, reutilizadas=reutilizadas,
                                      pendientes=pendientes, hubo_busqueda=de_esta_busqueda is not None,
                                      encontradas=encontradas_en_la_busqueda(eventos))

        if any(e["event"] == "cv_saved" for e in eventos):
            vacante_id = next(e["payload"]["vacante_id"] for e in eventos if e["event"] == "cv_saved")
            vacante = self.repo.obtener_vacante(vacante_id)
            self._decir(f"Tu CV adaptado para {vacante.titulo} · {vacante.empresa} está listo para descargar. "
                        "Postularte lo hacés vos desde el link de la vacante.",
                        run_id=respuesta.run_id, tipo="cv_final", datos={"vacante_id": vacante_id})

        pendiente = respuesta.pendiente
        # Propuestas de otros pedidos de esta conversación que siguen esperando tu decisión.
        otras = [(run_id, p) for run_id, p in self.agente.pendientes(conversacion_id=self.conv_id)
                 if run_id != respuesta.run_id]
        if pendiente is None:
            if otras and (evaluadas or descartadas):
                self._decir(self._aviso_de_abiertas(otras, nueva=False), run_id=respuesta.run_id)
            return
        accion = pendiente["accion"]
        datos = {"run_id": respuesta.run_id, "action_id": accion["action_id"], "version": accion["version"]}
        if pendiente["tipo"] == "aprobar_intencion":
            vacante = pendiente.get("vacante") or {}
            fit = ((pendiente.get("evaluacion") or {}).get("evaluacion") or {}).get("fit")
            aviso = (" " + self._aviso_de_abiertas(otras, nueva=True)) if otras else ""
            self._decir(f"La que mejor encaja es **{vacante.get('titulo')} · {vacante.get('empresa')}**"
                        + (f" ({fit}%)" if fit is not None else "") + ". ¿Te adapto el CV para esta vacante?" + aviso,
                        run_id=respuesta.run_id, tipo="propuesta", datos=datos)
        else:
            vacante = self.repo.obtener_vacante(accion["args"]["vacante_id"])
            self._decir(f"Te dejo el CV adaptado para **{vacante.titulo} · {vacante.empresa}** "
                        f"(versión {accion['version']}) para que lo revises.",
                        run_id=respuesta.run_id, tipo="cv", datos=datos)

    def _aviso_de_abiertas(self, otras: list[tuple[str, dict]], *, nueva: bool) -> str:
        """Avisa qué propuestas de antes siguen esperando tu decisión (más arriba en el chat)."""
        if len(otras) > 1:
            cuantas = f"{len(otras)} propuestas anteriores siguen"
        else:
            pendiente = otras[0][1]
            vacante = pendiente.get("vacante") or {}
            if not vacante:
                vacante_id = ((pendiente.get("accion") or {}).get("args") or {}).get("vacante_id")
                guardada = self.repo.obtener_vacante(vacante_id) if vacante_id else None
                vacante = {"titulo": guardada.titulo, "empresa": guardada.empresa} if guardada else {}
            fit = ((pendiente.get("evaluacion") or {}).get("evaluacion") or {}).get("fit")
            nombre = (f"**{vacante.get('titulo')} · {vacante.get('empresa')}**" if vacante else "otra vacante")
            que = "La propuesta anterior" if pendiente.get("tipo") == "aprobar_intencion" else "El CV en revisión"
            cuantas = f"{que} ({nombre}" + (f", {fit}%" if fit is not None else "") + ") sigue"
        return (f"{cuantas} esperando tu decisión más arriba"
                + (": podés responder la que prefieras." if nueva else "."))

    def _mensaje_de_vacantes(self, ids: list[str], descartadas: list[dict], *, run_id: str | None = None,
                             encabezado: str | None = None, reutilizadas: set[str] | None = None,
                             pendientes: list[str] | None = None, hubo_busqueda: bool = True,
                             encontradas: int | None = None) -> None:
        orden = {"avanzar": 0, "revisar": 1, "descartar": 2}
        resultados = [r for r in (self.repo.ultima_evaluacion(self.user_id, vid) for vid in ids) if r]
        resultados.sort(key=lambda r: (orden[r.recomendacion], -(r.evaluacion.fit if r.evaluacion else 0)))
        lineas = []
        for r in resultados[:5]:
            vacante = self.repo.obtener_vacante(r.vacante_id)
            lineas.append(f"{vacante.titulo} · {vacante.empresa} ({r.evaluacion.fit if r.evaluacion else '-'}%, "
                          f"{r.recomendacion})")
        recomendadas = sum(1 for r in resultados if r.recomendacion == "avanzar")
        reutilizadas = {vid for vid in (reutilizadas or set()) if vid in ids}
        conocidas = ((" 1 ya la habías visto y no cambió: no la volví a evaluar." if len(reutilizadas) == 1 else
                      f" {len(reutilizadas)} ya las habías visto y no cambiaron: no las volví a evaluar.")
                     if reutilizadas else "")
        # Las que la búsqueda trajo pero no se evaluaron (se evalúan de a 10). Quedan guardadas en el
        # mensaje: el próximo pedido las ve en su contexto y "evaluá las que faltan" evalúa esas.
        faltan = f" Quedan {_cantidad(len(pendientes), 'vacante', 'vacantes')} por evaluar." if pendientes else ""
        verbo = "Encontré" if hubo_busqueda else "Evalué"
        mas = "" if hubo_busqueda else " más"
        cuantas_recomendadas = _cantidad(recomendadas, 'recomendada', 'recomendadas')
        if encabezado is None and hubo_busqueda and encontradas:
            # "Encontré" cuenta lo que trajo la búsqueda; "evalué", lo que se evaluó: así las cuentas cierran.
            fuera = ((" (1 no cumple tus condiciones)" if len(descartadas) == 1 else
                      f" ({len(descartadas)} no cumplen tus condiciones)") if descartadas else "")
            evaluables = encontradas - len(descartadas)
            quedan = len(pendientes or [])
            # Las que no se evaluaron ahora ni quedan pendientes ya tenían una evaluación de antes.
            de_antes = max(0, evaluables - len(resultados) - quedan)
            if quedan:
                evalue = f"Evalué las {len(resultados)} más parecidas a tu perfil"
            elif len(resultados) == 1 and not de_antes:
                evalue = "La evalué"
            elif de_antes:
                evalue = f"Evalué {len(resultados)}"
            else:
                evalue = f"Evalué las {len(resultados)}"
            antes = ""
            if de_antes:
                antes = (" La otra ya la habías evaluado antes." if de_antes == 1 else
                         f" Las otras {de_antes} ya las habías evaluado antes.")
            encabezado = (f"Encontré {_cantidad(encontradas, 'vacante', 'vacantes')}{fuera}. "
                          f"{evalue} ({cuantas_recomendadas}).{antes}{conocidas}")
        titulo = encabezado or (f"{verbo} {_cantidad(len(resultados), 'vacante', 'vacantes')}{mas} "
                                f"({cuantas_recomendadas}).{conocidas}")
        # El aviso de las pendientes va al final (la pantalla lo muestra debajo de las tarjetas).
        texto = titulo + (" " + "; ".join(lineas) + "." if lineas else "") + faltan
        datos = {"encabezado": titulo, "ids": [r.vacante_id for r in resultados], "descartadas": descartadas,
                 "reutilizadas": sorted(reutilizadas)}
        if pendientes is not None:  # una vacante pegada a mano no toca las pendientes de la última búsqueda
            datos["pendientes"] = list(pendientes)
        self._decir(texto, run_id=run_id, tipo="vacantes", datos=datos)
