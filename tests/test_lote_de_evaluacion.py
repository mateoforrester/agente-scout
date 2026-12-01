"""Evaluar en lote: el modelo decide cuándo evaluar y el código arma la lista completa de ids.

Caso real: la búsqueda eligió 10 vacantes y el modelo pasó solo las primeras 4 (la cuarta con
una coma pegada). Las otras 6 no se evaluaban ni figuraban como pendientes.
"""

from datetime import datetime, timedelta, timezone

from scout import inspeccion
from scout.agent import AgentDecision, ScoutAgent, ScriptedDecider
from scout.agent.graph import completar_lote
from scout.chat import Conversacion
from scout.config import ScoutSettings
from scout.demo import perfil_demo, proveedor_demo
from scout.schemas import Preferencias, Vacante
from scout.sources import ResultadoFuente
from scout.sources.detalle import FixtureDetalleFetcher

DIEZ = [f"himalayas:{i:02d}" for i in range(10)]
NUEVE = [f"getonboard:{i:02d}" for i in range(9)]


def _busqueda(seleccion=DIEZ, pendientes=NUEVE):
    return {"tool": "buscar_vacantes", "ok": True, "content": "",
            "metadata": {"vacante_ids": list(seleccion), "pendientes_ids": list(pendientes)}}


def _evaluacion(ids):
    return {"tool": "evaluar_fit", "ok": True, "content": "",
            "metadata": {"resultados": [{"vacante_id": vid} for vid in ids]}}


def test_completa_las_elegidas_por_la_busqueda():
    # Lo que pasó: 4 de 10, la última con una coma pegada.
    pedidos = DIEZ[:3] + [DIEZ[3] + ","]
    assert completar_lote(pedidos, [_busqueda()]) == DIEZ


def test_segundo_lote_y_las_que_faltan_de_la_busqueda_anterior():
    # Segundo lote en el mismo pedido: 3 de las 9 en espera → las 9 (no se mezclan con las elegidas).
    assert completar_lote(NUEVE[:3], [_busqueda(), _evaluacion(DIEZ)]) == NUEVE
    # "Evaluá las que faltan" en otro pedido (sin búsqueda): se completa con las pendientes previas.
    assert completar_lote(NUEVE[:2], [], NUEVE) == NUEVE
    # Nunca más de 10 por llamada.
    doce = [f"getonboard:x{i}" for i in range(12)]
    assert completar_lote(doce[:1], [], doce) == doce[:10]


def test_no_toca_los_pedidos_puntuales_ni_repite_evaluadas():
    # Una vacante puntual que nombró el usuario, aunque esté entre las pendientes.
    assert completar_lote([NUEVE[4]], [], NUEVE, nombradas={NUEVE[4]}) == [NUEVE[4]]
    # Una vacante que no viene de ninguna búsqueda (ya evaluada o pegada a mano).
    assert completar_lote(["getonboard:crimson"], [_busqueda()]) == ["getonboard:crimson"]
    assert completar_lote(["getonboard:crimson"], [], NUEVE) == ["getonboard:crimson"]
    # Volver a evaluar una después de profundizarla: solo esa, no las otras ya evaluadas.
    assert completar_lote([DIEZ[2]], [_busqueda(), _evaluacion(DIEZ)]) == [DIEZ[2]]
    # Sin búsqueda y sin pendientes: queda como lo pidió el modelo (limpio).
    assert completar_lote([" himalayas:01 ", "himalayas:01"], []) == ["himalayas:01"]


class _Fuente:
    nombre, idioma_consulta = "getonboard", "es"

    def __init__(self, vacantes):
        self.vacantes = vacantes

    def buscar(self, consulta, *, max_resultados):
        return ResultadoFuente(fuente=self.nombre, ok=True, status="success", vacantes=self.vacantes)

    def close(self):
        pass


def _doce_de_atencion_al_cliente():
    ahora = datetime.now(timezone.utc)
    return [Vacante(id=f"getonboard:atencion-{i}", fuente="getonboard", titulo=f"Atención al cliente {i}",
                    empresa=f"Empresa Ficticia {i}", modalidad="remoto",
                    descripcion="Atención al cliente por chat, mail y teléfono con CRM. " * 3,
                    publicada_en=ahora - timedelta(hours=i + 1)) for i in range(12)]


# De punta a punta: el modelo pasa 4 de las 10 elegidas y se evalúan las 10; el chat dice cuántas
# encontró, cuántas evaluó y cuántas quedan, y las cuentas cierran.
def test_el_modelo_pasa_cuatro_y_se_evaluan_las_diez(tmp_path):
    def evaluar_solo_cuatro(vista):
        elegidas = next(o for o in vista.observaciones if o["tool"] == "buscar_vacantes")["metadata"]["vacante_ids"]
        return AgentDecision(action="tool", tool_name="evaluar_fit",
                             arguments={"vacante_ids": elegidas[:3] + [elegidas[3] + ","]})

    decider = ScriptedDecider([
        AgentDecision(action="tool", tool_name="buscar_vacantes", arguments={"consulta": "atención al cliente"}),
        evaluar_solo_cuatro,
        AgentDecision(action="final", final_answer="Listo."),
    ])
    agente = ScoutAgent(ScoutSettings(scout_data_dir=tmp_path, scout_offline=True), "u1",
                        provider=proveedor_demo(), decider=decider,
                        sources=[_Fuente(_doce_de_atencion_al_cliente())], fetcher=FixtureDetalleFetcher())
    agente.memory.guardar_perfil(perfil_demo())
    agente.memory.guardar_preferencias(Preferencias(pais_residencia="AR"))
    chat = Conversacion(agente)
    chat.pedir("buscame vacantes de atención al cliente")

    eventos = agente.traces.read_all()
    busqueda = next(e["payload"] for e in eventos if e["event"] == "observation"
                    and e["payload"]["tool"] == "buscar_vacantes")
    elegidas, pendientes = busqueda["metadata"]["vacante_ids"], busqueda["metadata"]["pendientes_ids"]
    evaluacion = next(e["payload"] for e in eventos if e["event"] == "observation"
                      and e["payload"]["tool"] == "evaluar_fit")
    assert len(elegidas) == 10 and len(pendientes) == 2
    assert [r["vacante_id"] for r in evaluacion["metadata"]["resultados"]] == elegidas
    completado = next(e["payload"] for e in eventos if e["event"] == "lote_completado")
    assert completado == {**completado, "pedidos": 4, "evaluadas": 10, "agregadas": 6}
    fila = next(f for f in inspeccion.traza_legible(eventos) if f["evento"] == "lote_completado")
    assert fila["actor"] == "código" and "el modelo pasó 4 y se evalúan 10" in fila["detalle"]

    mensaje = [m for m in chat.mensajes() if m["tipo"] == "vacantes"][-1]
    assert mensaje["content"].startswith("Encontré 12 vacantes. Evalué las 10 más parecidas a tu perfil (")
    assert mensaje["content"].endswith("Quedan 2 vacantes por evaluar.")
    assert mensaje["datos"]["pendientes"] == pendientes
    agente.close()


# El encabezado cuenta bien lo que pasó: evaluadas ahora, pendientes y evaluadas de antes.
def test_el_mensaje_distingue_pendientes_de_evaluadas_antes(tmp_path):
    import json
    from pathlib import Path

    from scout.schemas import EvaluacionFit, ResultadoFit

    agente = ScoutAgent(ScoutSettings(scout_data_dir=tmp_path, scout_offline=True), "u1",
                        provider=proveedor_demo(), sources=[], fetcher=FixtureDetalleFetcher())
    chat = Conversacion(agente)
    vacantes = [Vacante.model_validate(v)
                for v in json.loads(Path("evals/datos/vacantes.json").read_text(encoding="utf-8"))[:3]]
    for v in vacantes:
        agente.repo.guardar_vacante(v)
        agente.repo.guardar_evaluacion("u1", ResultadoFit(
            vacante_id=v.id, status="EVALUADA", recomendacion="avanzar",
            evaluacion=EvaluacionFit(fit=80, justificacion="Encaje alto con el perfil.", confianza=0.9)))
    ids = [v.id for v in vacantes]

    def encabezado(**kwargs):
        chat._mensaje_de_vacantes(ids[:2], [], **kwargs)
        return chat.mensajes()[-1]["datos"]["encabezado"]

    assert encabezado(pendientes=[ids[2]], encontradas=3) == \
        "Encontré 3 vacantes. Evalué las 2 más parecidas a tu perfil (2 recomendadas)."
    assert encabezado(pendientes=[], encontradas=3) == \
        "Encontré 3 vacantes. Evalué 2 (2 recomendadas). La otra ya la habías evaluado antes."
    assert encabezado(pendientes=[], encontradas=6) == \
        "Encontré 6 vacantes. Evalué 2 (2 recomendadas). Las otras 4 ya las habías evaluado antes."
    assert encabezado(pendientes=[], encontradas=2) == "Encontré 2 vacantes. Evalué las 2 (2 recomendadas)."
    descartada = [{"vacante_id": "x", "titulo": "X", "motivo": "presencial"}]
    chat._mensaje_de_vacantes(ids[:1], descartada, pendientes=[], encontradas=2)
    assert chat.mensajes()[-1]["datos"]["encabezado"] == \
        "Encontré 2 vacantes (1 no cumple tus condiciones). La evalué (1 recomendada)."
    agente.close()
