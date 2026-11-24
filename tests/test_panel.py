"""El panel "Actividad del agente": lo que cuenta el grafo y cómo se lee (solo observa).

Referencias: el laboratorio de C13 (nodos corriendo / hecho / esperando / error, "decidido por",
chips de clases) y la demo GIntegraIA (llamadas al modelo con tokens y ms, pedidos con su costo).
"""

import json
import sqlite3

from fastapi.testclient import TestClient
import pytest

from scout import api, inspeccion
from scout.agent.graph import NODOS_INFO
from scout.vacancy_repo import VacancyRepo
from tests.test_agent_graph import _agente, _decidir
from tests.test_api import _servicio


def _eventos(agente, run_id):
    return agente.traces.read_all(run_id=run_id)


# Cada nodo del grafo tiene su ficha (qué hace, quién decide, archivo, clase): no se desactualiza.
def test_cada_nodo_tiene_su_ficha(tmp_path):
    agente, _ = _agente(tmp_path)
    nodos = {n for n in agente.graph.get_graph().nodes if not n.startswith("__")}
    assert nodos == set(NODOS_INFO)
    for ficha in NODOS_INFO.values():
        assert {"subtitulo", "que_hace", "decide", "archivo", "clase"} <= set(ficha)
        assert ficha["decide"] in {"código", "modelo", "vos"}


# El grafo cuenta su ciclo de vida: empezó → terminó, o esperando en una pausa (C11).
def test_seguimiento_de_nodos_con_pausa(tmp_path):
    agente, _ = _agente(tmp_path)
    r1 = agente.pedir("buscame vacantes de backend python")
    eventos = _eventos(agente, r1.run_id)
    de_nodo = [(e["event"], e["payload"]["node"]) for e in eventos if e["event"].startswith("node_")]
    assert de_nodo[0] == ("node_started", "preparar") and de_nodo[1] == ("node_completed", "preparar")
    assert de_nodo[-2:] == [("node_started", "aprobar_intencion"), ("node_waiting", "aprobar_intencion")]

    # Al reanudar, el nodo de la pausa vuelve a correr (C11 p15) y termina.
    agente.responder(r1.run_id, _decidir(r1.pendiente, "reject"))
    despues = [(e["event"], e["payload"]["node"]) for e in _eventos(agente, r1.run_id) if e["event"].startswith("node_")]
    assert ("node_completed", "aprobar_intencion") in despues and despues[-1] == ("node_completed", "persistir")


def test_un_nodo_que_falla_queda_en_rojo(tmp_path):
    agente, _ = _agente(tmp_path)
    agente.memory.cargar_perfil = lambda: (_ for _ in ()).throw(RuntimeError("base caída"))
    with pytest.raises(RuntimeError):
        agente.pedir("buscame vacantes")
    eventos = agente.traces.read_all()
    fallo = next(e for e in eventos if e["event"] == "node_failed")
    assert fallo["payload"]["node"] == "preparar" and fallo["payload"]["error_type"] == "RuntimeError"
    grafo = inspeccion.estado_del_grafo(eventos, nodos=list(NODOS_INFO), proximos=[])
    assert grafo["nodos"]["preparar"] == "error" and grafo["nodos"]["decidir"] == "sin_ejecutar"


# Colores del grafo según lo que pasó (leyenda del laboratorio de C13).
def test_estado_del_grafo(tmp_path):
    agente, _ = _agente(tmp_path)
    r1 = agente.pedir("buscame vacantes de backend python")
    eventos = _eventos(agente, r1.run_id)
    grafo = inspeccion.estado_del_grafo(eventos, nodos=list(NODOS_INFO), proximos=["aprobar_intencion"])
    assert grafo["nodos"]["preparar"] == grafo["nodos"]["ejecutar_tool"] == "hecho"
    assert grafo["nodos"]["aprobar_intencion"] == "esperando"
    assert grafo["nodos"]["generar_cv"] == grafo["nodos"]["revisar_cv"] == "sin_ejecutar"
    assert ["preparar", "decidir"] in grafo["aristas"] and ["ejecutar_tool", "aprobar_intencion"] in grafo["aristas"]

    # Un nodo que quedó "corriendo" sin pedido activo se cortó a mitad: se ve como error.
    cortado = eventos[:3]  # solo empezó "preparar"
    assert inspeccion.estado_del_grafo(cortado, nodos=["preparar"], proximos=[])["nodos"]["preparar"] == "error"
    assert inspeccion.estado_del_grafo(cortado, nodos=["preparar"], proximos=["preparar"])["nodos"]["preparar"] == "corriendo"


def test_modelo_resumen_clases_y_decidido_por(tmp_path):
    agente, _ = _agente(tmp_path)
    r1 = agente.pedir("buscame vacantes de backend python")
    eventos = _eventos(agente, r1.run_id)

    llamadas = inspeccion.llamadas_al_modelo(eventos)
    assert [l["eligio"] for l in llamadas] == ["buscar_vacantes", "evaluar_fit", "proponer_adaptar_cv"]
    assert all(l["decidido_por"] == "guion" and l["ms"] is not None for l in llamadas)  # en los tests decide un guion

    resumen = inspeccion.resumen_del_pedido(eventos, {"tokens": "0 / 0", "costo_usd": 0.0})
    assert resumen["llamadas_modelo"] == 3 and resumen["tools"] == 3 and resumen["pausas"] == 1
    assert resumen["estado"] == "esperando"

    clases = inspeccion.clases_en_uso(eventos)
    assert clases["C9 Tools"] and clases["C10 Skills y memoria"] and clases["C11 HITL"] and clases["C13 Fuentes"]
    assert not clases["C12 Generador–Revisor"]  # todavía no se generó el CV

    quien = [l["quien"] for l in inspeccion.decidido_por(eventos)]
    assert quien[0] == "código" and "guion" in quien and quien[-1] == "vos"

    # La traza legible: actor, nivel y desplegable con los argumentos y el resultado de cada tool.
    filas = inspeccion.traza_legible(eventos)
    tool = next(f for f in filas if f["evento"] == "observation")
    assert tool["actor"] == "buscar_vacantes" and tool["nivel"] == "ok" and "resultado" in tool["datos"]
    assert next(f for f in filas if f["evento"] == "node_waiting")["nivel"] == "pausa"


# El costo del pedido queda guardado con el run; una base vieja se migra sola.
def test_costo_del_pedido_y_migracion(tmp_path):
    vieja = tmp_path / "vieja.sqlite"
    conn = sqlite3.connect(vieja)
    conn.execute("CREATE TABLE runs (run_id TEXT PRIMARY KEY, thread_id TEXT NOT NULL, user_id TEXT NOT NULL,"
                 " objetivo TEXT NOT NULL, created_at TEXT NOT NULL)")
    conn.execute("INSERT INTO runs VALUES ('run-1', 'thr-1', 'u', 'algo', '2026-11-01T00:00:00+00:00')")
    conn.commit()
    conn.close()
    repo = VacancyRepo(vieja)
    assert repo.pedidos("u")[0]["costo_usd"] is None
    repo.cerrar_run("run-1", input_tokens=1000, output_tokens=50, costo_usd=0.0003, stop_reason="final_answer")
    pedido = repo.pedidos("u")[0]
    assert pedido["input_tokens"] == 1000 and pedido["costo_usd"] == 0.0003 and pedido["stop_reason"] == "final_answer"

    agente, _ = _agente(tmp_path / "otra")
    r1 = agente.pedir("buscame vacantes de backend python")
    agente.responder(r1.run_id, _decidir(r1.pendiente, "reject"))
    cerrado = next(p for p in agente.repo.pedidos("user-1") if p["run_id"] == r1.run_id)
    assert cerrado["stop_reason"] and cerrado["costo_usd"] is not None


# Por la API: el grafo para dibujar, la inspección completa y los eventos en vivo en orden.
def test_panel_por_la_api(tmp_path):
    servicio = _servicio(tmp_path)
    api.usar_servicio(servicio)
    with TestClient(api.app) as client:
        arquitectura = client.get("/arquitectura").json()
        assert set(arquitectura["nodos_info"]) == set(arquitectura["nodos"])
        assert any(a["condicional"] for a in arquitectura["aristas"]) and any(not a["condicional"] for a in arquitectura["aristas"])
        assert all(a["origen"] != a["destino"] for a in arquitectura["aristas"])

        conv = client.post("/conversaciones").json()["conv_id"]
        vacia = client.get(f"/conversaciones/{conv}/inspeccion").json()
        assert vacia["resumen"] is None and set(vacia["grafo"]["nodos"].values()) == {"sin_ejecutar"}

        with client.stream("POST", f"/conversaciones/{conv}/pedidos/stream",
                           json={"texto": "buscame algo de atención al cliente"}) as respuesta:
            texto = "".join(respuesta.iter_text())
        bloques = [b for b in texto.split("\n\n") if b.strip()]
        tipos = [b.split("\n")[0].removeprefix("event: ") for b in bloques]
        assert {"progreso", "nodo", "skill", "modelo", "tool"} <= set(tipos) and tipos[-1] == "pausado"
        nodos = [json.loads(b.split("data: ", 1)[1]) for b in bloques if b.startswith("event: nodo")]
        assert nodos[0] == {**nodos[0], "nodo": "preparar", "estado": "corriendo"}
        assert nodos[-1]["nodo"] == "aprobar_intencion" and nodos[-1]["estado"] == "esperando"
        tools = [json.loads(b.split("data: ", 1)[1]) for b in bloques if b.startswith("event: tool")]
        assert any(t.get("clase") == "C13 Fuentes" for t in tools)  # el backend dice qué clase muestra cada tool
        assert "valeria.rinaldi" not in texto  # el contacto del perfil nunca va en los eventos

        datos = client.get(f"/conversaciones/{conv}/inspeccion").json()
        assert datos["grafo"]["nodos"]["aprobar_intencion"] == "esperando"
        assert datos["resumen"]["estado"] == "esperando" and datos["modelo"] and datos["decidido_por"]
        assert datos["clases"]["C11 HITL"] and datos["pedidos"][0]["stop_reason"] == "esperando tu decisión"
        assert client.get(f"/conversaciones/{conv}/pedidos").status_code == 200
        assert client.get("/conversaciones/no-existe/pedidos").status_code == 404
        totales = next(c for c in client.get("/conversaciones").json() if c["conv_id"] == conv)
        assert "tokens" in totales and "costo_usd" in totales
    api.usar_servicio(None)


# "Decidido por" en castellano y diciendo qué se decidió (antes: "vos approve (revisión)" para las dos pausas).
def test_decidido_por_legible():
    from scout.inspeccion import decidido_por

    def evento(**p):
        return {"event": "human_decision", "payload": p}

    lineas = decidido_por([
        evento(decision="approve", pausa="aprobar_intencion"),
        evento(decision="edit", pausa="revisar_cv"),
        evento(decision="reject", pausa="revisar_cv"),
        evento(decision="approve", origin="explicit_request", pausa="pedido_explicito"),
        evento(decision="approve"),  # traza vieja, sin la pausa
    ])
    assert [l["que"] for l in lineas] == ["aprobó adaptar el CV", "editó el CV adaptado", "rechazó el CV adaptado",
                                         "pidió adaptar el CV (botón)", "aprobó"]
