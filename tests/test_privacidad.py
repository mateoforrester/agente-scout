"""Privacidad: "Borrar todo" no deja rastros del usuario en ningún archivo de datos.

Se busca una frase única en los **bytes** de cada archivo (memoria, repo, checkpoints y traza): no
alcanza con que la app diga que borró; tiene que no estar. Antes del arreglo del 20/11, el pedido
quedaba en la traza y el State (con el CV en revisión) en los checkpoints de LangGraph.
"""

from fastapi.testclient import TestClient

from scout import api
from tests.test_api import _decision, _servicio

MARCA = "marcador-privado-zq81"


def _archivos(servicio):
    s = servicio.agente.settings
    return [s.memory_db_path, s.vacancy_db_path, s.checkpoint_db_path, s.trace_path]


def _aparece_en_algun_archivo(servicio, texto: str) -> list[str]:
    encontrados = []
    for ruta in _archivos(servicio):
        for archivo in (ruta, ruta.with_name(ruta.name + "-wal")):
            if archivo.exists() and texto.encode() in archivo.read_bytes():
                encontrados.append(archivo.name)
    return encontrados


def test_borrar_todo_no_deja_rastros(tmp_path):
    servicio = _servicio(tmp_path)
    api.usar_servicio(servicio)
    with TestClient(api.app) as client:
        conv = client.post("/conversaciones").json()["conv_id"]
        run = client.post(f"/conversaciones/{conv}/pedidos",
                          json={"texto": f"buscame algo de atención al cliente {MARCA}"}).json()
        cv = client.post(f"/runs/{run['run_id']}/decisiones", json=_decision(run, "approve")).json()
        contacto = "valeria.rinaldi@example.com"  # el encabezado del CV en revisión lleva el contacto
        assert contacto in cv["pendiente"]["args"]["contenido"]
        assert _aparece_en_algun_archivo(servicio, MARCA)  # antes de borrar, está

        assert client.delete("/datos", params={"confirmar": True}).status_code == 204

        assert _aparece_en_algun_archivo(servicio, MARCA) == []
        assert _aparece_en_algun_archivo(servicio, contacto) == []
        assert client.get("/conversaciones").json() == [] and client.get("/perfil").status_code == 404
        assert servicio.agente.traces.read_all() == []
    api.usar_servicio(None)


# Borrar una conversación se lleva sus checkpoints y su traza, pero no toca las otras.
def test_borrar_conversacion_se_lleva_su_rastro(tmp_path):
    servicio = _servicio(tmp_path)
    api.usar_servicio(servicio)
    with TestClient(api.app) as client:
        borrar = client.post("/conversaciones").json()["conv_id"]
        queda = client.post("/conversaciones").json()["conv_id"]
        r1 = client.post(f"/conversaciones/{borrar}/pedidos", json={"texto": f"buscame atención al cliente {MARCA}"}).json()
        r2 = client.post(f"/conversaciones/{queda}/pedidos", json={"texto": "buscame atención al cliente"}).json()

        assert client.delete(f"/conversaciones/{borrar}").status_code == 204
        assert servicio.agente.traces.read_all(run_id=r1["run_id"]) == []
        thread = servicio.agente.graph.checkpointer.get_tuple(
            {"configurable": {"thread_id": servicio.repo.thread_de(r2["run_id"])}})
        assert thread is not None  # la otra conversación conserva su checkpoint
        assert servicio.agente.traces.read_all(run_id=r2["run_id"])
        assert client.get(f"/runs/{r2['run_id']}").json()["estado"] == "esperando_decision"
    api.usar_servicio(None)
