from datetime import datetime, timezone

from scout.feedback import confirmar_preferencia, proponer_preferencia
from scout.memory import CandidateMemory
from scout.schemas import Feedback, Perfil, Preferencias
from scout.sources import FixtureSource
from scout.tools import ExecutionContext, ToolCall, ToolPolicy, ToolRegistry
from scout.tools.buscar_vacantes import crear_buscar_vacantes
from scout.vacancy_repo import VacancyRepo

VACANTES = {v.id: v for v in FixtureSource().buscar("", max_resultados=50).vacantes}
PREFS = Preferencias(pais_residencia="AR", sueldo_minimo=3000, moneda="USD")


def _feedback(motivo, interes=False):
    return Feedback(vacante_id="x", interes=interes, motivo=motivo)


def test_motivo_de_modalidad():
    hibrida = next(v for v in VACANTES.values() if v.modalidad == "hibrido")
    propuesta = proponer_preferencia(_feedback("Es híbrida y no quiero ir a la oficina"), hibrida, PREFS)
    assert propuesta.campo == "modalidad" and set(propuesta.valor) == {"remoto", "presencial"}
    assert propuesta.pregunta == "¿Evito vacantes híbridas de ahora en más?"


def test_motivo_de_sector():
    propuesta = proponer_preferencia(_feedback("No me interesa fintech"), VACANTES["fixture:001"], PREFS,
                                     sector="fintech")
    assert propuesta.campo == "sectores_evitar" and propuesta.valor == ["fintech"]


def test_motivo_de_sueldo():
    vacante = VACANTES["fixture:001"]  # paga hasta 4500 USD
    propuesta = proponer_preferencia(_feedback("Pagan poco para lo que piden"), vacante, PREFS)
    assert propuesta.campo == "sueldo" and propuesta.valor == {"monto": 5000, "moneda": "USD"}


# Un motivo puntual, un feedback positivo o uno sin motivo no se convierten en regla general.
def test_sin_regla_general():
    vacante = VACANTES["fixture:001"]
    assert proponer_preferencia(_feedback("No me gusta la empresa"), vacante, PREFS) is None
    assert proponer_preferencia(_feedback("me pareció poco interesante"), vacante, PREFS) is None
    assert proponer_preferencia(_feedback("Es remota, genial", interes=True), vacante, PREFS) is None
    assert proponer_preferencia(_feedback(None), vacante, PREFS) is None


# No se propone lo que ya está en las preferencias.
def test_no_propone_lo_que_ya_esta():
    hibrida = next(v for v in VACANTES.values() if v.modalidad == "hibrido")
    prefs = PREFS.model_copy(update={"modalidad": ["remoto"]})
    assert proponer_preferencia(_feedback("es híbrida"), hibrida, prefs) is None


# Pedido de Gabriel: mostrar que el feedback cambia el comportamiento. Antes de confirmar, la
# búsqueda deja pasar una vacante híbrida; después de confirmar la preferencia, la descarta.
def test_el_feedback_confirmado_cambia_la_busqueda(tmp_path):
    memory = CandidateMemory(tmp_path / "memory.sqlite", "user-1")
    memory.guardar_perfil(Perfil.con_ids({"skills": [{"nombre": "Python"}],
                                          "experiencias": [{"empresa": "Acme", "rol": "Backend Developer"}]}))
    memory.guardar_preferencias(Preferencias(pais_residencia="AR"))
    repo = VacancyRepo(tmp_path / "vacancies.sqlite")
    registry = ToolRegistry()
    registry.register(crear_buscar_vacantes(
        user_id="user-1", sources=[FixtureSource()], repo=repo, cargar_perfil=memory.cargar_perfil,
        cargar_preferencias=memory.cargar_preferencias, now=lambda: datetime(2026, 11, 6, 12, tzinfo=timezone.utc),
    ))

    def buscar():
        return registry.run(ToolCall(tool_name="buscar_vacantes", arguments={"consulta": "backend", "dias": 30}),
                            context=ExecutionContext(user_id="user-1"), policy=ToolPolicy()).metadata["vacante_ids"]

    hibrida = next(vid for vid in buscar() if repo.obtener_vacante(vid).modalidad == "hibrido")

    propuesta = proponer_preferencia(_feedback("es híbrida, no me sirve"), repo.obtener_vacante(hibrida),
                                     memory.cargar_preferencias())
    assert hibrida in buscar()  # proponer no cambia nada: falta la confirmación del usuario
    confirmar_preferencia(memory, propuesta)

    assert hibrida not in buscar()
    activa = next(i for i in memory.historial() if i["key"] == "modalidad" and i["status"] == "active")
    assert activa["source"] == "user_feedback"
