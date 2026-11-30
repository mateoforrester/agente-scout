"""Conversaciones separadas (sesiones): el chat y los pedidos son de cada
conversación; perfil, preferencias, evaluaciones y CV son del usuario y se comparten."""

from scout import inspeccion
from scout.agent import AgentDecision, ScoutAgent, ScriptedDecider
from scout.chat import Conversacion
from scout.config import ScoutSettings
from scout.demo import perfil_demo, proveedor_demo
from scout.schemas import Preferencias
from scout.sources import FixtureSource
from scout.sources.detalle import FixtureDetalleFetcher
from scout.memory.vacancy_repo import VacancyRepo


def _agente(tmp_path, decider=None) -> ScoutAgent:
    agente = ScoutAgent(ScoutSettings(scout_data_dir=tmp_path, scout_offline=True, input_usd_per_million=1.0),
                        "u1", provider=proveedor_demo(), decider=decider, sources=[FixtureSource()],
                        fetcher=FixtureDetalleFetcher())
    agente.memory.guardar_perfil(perfil_demo())
    agente.memory.guardar_preferencias(Preferencias(pais_residencia="AR"))
    return agente


def test_repo_conversaciones(tmp_path):
    repo = VacancyRepo(tmp_path / "v.sqlite")
    a, b = repo.crear_conversacion("u1"), repo.crear_conversacion("u1")
    repo.guardar_mensaje("u1", "user", "buscame algo de atención al cliente remoto en Argentina", conv_id=a)
    repo.titular_conversacion(a, "buscame algo de atención al cliente remoto en Argentina con buen sueldo")
    repo.titular_conversacion(a, "otro título")  # el título solo se pone una vez
    repo.guardar_mensaje("u1", "user", "hola", conv_id=b)

    titulos = {c["conv_id"]: c["titulo"] for c in repo.listar_conversaciones("u1")}
    assert titulos[a].startswith("buscame algo de atención") and titulos[a].endswith("…") and titulos[b] is None
    assert [m["content"] for m in repo.historial("u1", conv_id=b)] == ["hola"]
    repo.borrar_conversacion("u1", b)
    assert [c["conv_id"] for c in repo.listar_conversaciones("u1")] == [a]


# Lo anterior a las conversaciones no se pierde: va a una "Conversación anterior".
def test_migra_mensajes_sin_conversacion(tmp_path):
    repo = VacancyRepo(tmp_path / "v.sqlite")
    repo.guardar_mensaje("u1", "user", "mensaje viejo")
    repo.registrar_run("u1", "run-1", "pedido viejo", thread_id="thr-1")
    conv = repo.migrar_sin_conversacion("u1")
    assert repo.listar_conversaciones("u1")[0]["titulo"] == "Conversación anterior"
    assert repo.historial("u1", conv_id=conv)[0]["content"] == "mensaje viejo"
    assert repo.listar_runs("u1", conv_id=conv) == ["run-1"]
    assert repo.migrar_sin_conversacion("u1") is None  # idempotente


# El agente ve solo el chat de su conversación; la respuesta va a la conversación del pedido
# y cada evento de la traza lleva la conversación como session_id.
def test_el_agente_ve_solo_su_conversacion(tmp_path):
    decider = ScriptedDecider([AgentDecision(action="final", final_answer="Respuesta A"),
                               AgentDecision(action="final", final_answer="Respuesta B")])
    agente = _agente(tmp_path, decider)
    a, b = agente.repo.crear_conversacion("u1"), agente.repo.crear_conversacion("u1")

    r1 = agente.pedir("tema de la conversación A", conversacion_id=a)
    agente.pedir("tema de la conversación B", conversacion_id=b)

    assert "tema de la conversación A" not in decider.vistas[1].contexto
    assert [m["content"] for m in agente.historial(conversacion_id=a)] == ["tema de la conversación A", "Respuesta A"]
    assert {e["session_id"] for e in agente.traces.read_all(run_id=r1.run_id)} == {a}


# Las propuestas pendientes son de la conversación donde nacieron; perfil y vacantes se comparten.
def test_pendientes_por_conversacion_y_memoria_compartida(tmp_path):
    agente = _agente(tmp_path)
    a, b = agente.repo.crear_conversacion("u1"), agente.repo.crear_conversacion("u1")
    Conversacion(agente, a).pedir("buscame algo de atención al cliente")

    assert len(agente.pendientes(conversacion_id=a)) == 1 and agente.pendientes(conversacion_id=b) == []
    chat_b = Conversacion(agente, b)
    chat_b.sincronizar_pendientes()
    assert chat_b.mensajes() == []  # la propuesta de A no aparece en B
    agente.close()

    # En B, el agente tiene el perfil y las vacantes evaluadas en A: son memoria del usuario.
    decider = ScriptedDecider([AgentDecision(action="final", final_answer="Ok.")])
    otro = ScoutAgent(ScoutSettings(scout_data_dir=tmp_path, scout_offline=True), "u1", provider=proveedor_demo(),
                      decider=decider, sources=[FixtureSource()], fetcher=FixtureDetalleFetcher())
    otro.pedir("adaptame el CV para la de Puerto Sur", conversacion_id=b)
    contexto = decider.vistas[0].contexto
    assert "## Perfil" in contexto and "## Vacantes evaluadas recientes" in contexto
    assert "buscame algo de atención al cliente" not in contexto  # pero no el chat de A


def test_inspeccion_legible(tmp_path):
    agente = _agente(tmp_path)
    conv = agente.repo.crear_conversacion("u1")
    Conversacion(agente, conv).pedir("buscame algo de atención al cliente")
    run_id = inspeccion.ultimo_run(agente.repo, "u1", conv)
    eventos = inspeccion.eventos_del_run(agente.traces, run_id)

    filas = inspeccion.traza_legible(eventos)
    # Primero el nodo "preparar" empieza; adentro arranca el pedido (run_started).
    assert [f["evento"] for f in filas[:2]] == ["node_started", "run_started"]
    assert any("buscar_vacantes" in f["detalle"] for f in filas)
    estado = inspeccion.estado_legible(agente.estado(run_id), input_usd_per_million=1.0)
    assert estado["proximo_nodo"] == "aprobar_intencion" and estado["esperando"] == "tu decisión"
    assert estado["accion_pendiente"]["tool"] == "adaptar_cv"
    contexto = inspeccion.contexto_del_ultimo_paso(eventos)
    assert contexto["secciones"][0]["sección"].startswith("Skill:")
    memoria = inspeccion.memoria_legible(agente.memory)
    perfil = next(f for f in memoria if f["clave"] == "perfil")
    assert "[oculto]" in perfil["valor"] and "example.com" not in perfil["valor"]


# "Adaptame el CV para la de Puerto Sur" en otra conversación: la vacante ya evaluada la encuentra
# el código y llega identificada al contexto del agente (no depende de que el modelo la lea bien).
def test_la_vacante_nombrada_llega_identificada_en_otra_conversacion(tmp_path):
    busqueda = _agente(tmp_path)
    Conversacion(busqueda, busqueda.repo.crear_conversacion("u1", "a")).pedir("buscame algo de atención al cliente")
    puerto_sur = [v for v, _ in busqueda.repo.evaluaciones_recientes("u1", n=10) if "Puerto Sur" in v.empresa]
    busqueda.close()
    assert puerto_sur, "el modo demo tiene que haber evaluado la vacante de Puerto Sur"

    vistas = []
    decider = ScriptedDecider([lambda vista: (vistas.append(vista),
                                              AgentDecision(action="final", final_answer="Listo."))[1]])
    adaptar = _agente(tmp_path, decider)
    Conversacion(adaptar, adaptar.repo.crear_conversacion("u1", "b")).pedir("adaptame el CV para la de Puerto Sur")
    adaptar.close()
    contexto = vistas[0].contexto
    assert "Vacante que nombró el usuario" in contexto
    seccion = contexto.split("## Vacante que nombró el usuario")[1].split("## ")[0]
    assert puerto_sur[0].id in seccion and "El usuario se refiere a esta vacante" in seccion
