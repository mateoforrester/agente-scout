from datetime import datetime, timezone

from scout.schemas import Perfil, Preferencias
from scout.sources import FixtureSource, ResultadoFuente
from scout.tools import ExecutionContext, ToolCall, ToolPolicy, ToolRegistry
from scout.tools.buscar_vacantes import crear_buscar_vacantes
from scout.vacancy_repo import VacancyRepo

AHORA = datetime(2026, 11, 6, 12, 0, tzinfo=timezone.utc)

PERFIL = Perfil.con_ids({
    "skills": [{"nombre": "Python"}, {"nombre": "FastAPI"}],
    "experiencias": [{"empresa": "Acme", "rol": "Backend Developer", "tecnologias": ["Django"]}],
})
PREFS = Preferencias(pais_residencia="AR", modalidad=["remoto"])


class FuenteEspia:
    """Fuente falsa que registra la consulta recibida."""

    def __init__(self, nombre="himalayas", idioma="en", ok=True):
        self.nombre, self.idioma_consulta, self.ok = nombre, idioma, ok
        self.consultas = []

    def buscar(self, consulta, *, max_resultados):
        self.consultas.append(consulta)
        if not self.ok:
            return ResultadoFuente(fuente=self.nombre, ok=False, status="failed", error_code="timeout")
        return ResultadoFuente(fuente=self.nombre, ok=True, status="success")

    def close(self):
        pass


def _ejecutar(tmp_path, sources, *, perfil=PERFIL, user_id="user-1", repo=None, **args):
    repo = repo or VacancyRepo(tmp_path / "vacancies.sqlite")
    registry = ToolRegistry()
    registry.register(crear_buscar_vacantes(
        user_id="user-1",
        sources=sources,
        repo=repo,
        cargar_perfil=lambda: perfil,
        cargar_preferencias=lambda: PREFS,
        now=lambda: AHORA,
    ))
    return registry.run(
        ToolCall(tool_name="buscar_vacantes", arguments={"consulta": "python", **args}),
        context=ExecutionContext(user_id=user_id),
        policy=ToolPolicy(),
    )


# El prefiltro en código descarta lo que tiene una regla clara (país no elegible)
# y deja el resto para que lo evalúe el agente.
def test_prefiltro_descarta_pais_no_elegible(tmp_path):
    resultado = _ejecutar(tmp_path, [FixtureSource()])

    assert resultado.ok and resultado.metadata["status"] == "success"
    descartadas = {d["vacante_id"]: d["motivo"] for d in resultado.metadata["descartadas"]}
    assert "fixture:004" in descartadas and "AR" in descartadas["fixture:004"]
    assert "fixture:001" in resultado.metadata["vacante_ids"]
    assert "fixture:004" not in resultado.metadata["vacante_ids"]


# Una fuente caída no corta a las demás: el resultado es parcial y lo dice.
def test_fuente_caida_deja_resultado_parcial(tmp_path):
    resultado = _ejecutar(tmp_path, [FixtureSource(), FuenteEspia(ok=False)])

    assert resultado.ok and resultado.metadata["status"] == "partial"
    assert "no se pudo consultar himalayas" in resultado.content
    assert resultado.metadata["vacante_ids"]


# Si fallan todas, es un error: nunca "no hay vacantes" (C13).
def test_todas_caidas_es_error(tmp_path):
    resultado = _ejecutar(tmp_path, [FixtureSource(falla="timeout"), FuenteEspia(ok=False)])

    assert not resultado.ok
    assert resultado.metadata["status"] == "failed"
    assert resultado.metadata["error_code"] == "timeout"
    assert "no significa que no haya vacantes" in resultado.content


# Sin perfil confirmado la policy no deja buscar: no hay contra qué comparar.
def test_sin_perfil_no_busca(tmp_path):
    resultado = _ejecutar(tmp_path, [FixtureSource()], perfil=None)
    assert resultado.metadata["error_type"] == "authorization_error"


# La tool solo actúa para el dueño de la sesión (identidad del contexto confiable).
def test_otro_usuario_no_autorizado(tmp_path):
    resultado = _ejecutar(tmp_path, [FixtureSource()], user_id="intruso")
    assert resultado.metadata["error_type"] == "authorization_error"


# Una vacante que el usuario ya rechazó no se vuelve a proponer.
def test_rechazada_no_se_vuelve_a_proponer(tmp_path):
    repo = VacancyRepo(tmp_path / "vacancies.sqlite")
    repo.marcar_rechazada("user-1", "fixture:001", "es de una empresa que no me interesa")

    resultado = _ejecutar(tmp_path, [FixtureSource()], repo=repo)

    assert "fixture:001" not in resultado.metadata["vacante_ids"]
    motivos = {d["vacante_id"]: d["motivo"] for d in resultado.metadata["descartadas"]}
    assert motivos["fixture:001"] == "ya la rechazaste antes"


# "Últimos N días" deja afuera lo publicado antes.
def test_filtro_por_dias(tmp_path):
    # Con las fechas originales del fixture: este test fija su propio reloj (AHORA).
    resultado = _ejecutar(tmp_path, [FixtureSource(fechas_relativas=False)], dias=1)
    ids = resultado.metadata["vacante_ids"]
    assert "fixture:010" in ids  # publicada el 5/11 13:00, dentro de las últimas 24 h
    assert "fixture:001" not in ids  # publicada el 4/11, fuera del último día


# Cada fuente recibe la consulta en su idioma.
def test_consulta_en_el_idioma_de_cada_fuente(tmp_path):
    espia_en = FuenteEspia(nombre="himalayas", idioma="en")
    espia_es = FuenteEspia(nombre="getonboard", idioma="es")

    _ejecutar(tmp_path, [espia_es, espia_en], consulta="desarrollador python", consulta_en="python developer")

    assert espia_es.consultas == ["desarrollador python"]
    assert espia_en.consultas == ["python developer"]


class FixtureEnIngles(FixtureSource):
    """La misma fuente ficticia, pero consultada en inglés (como Himalayas)."""

    nombre = "fixture_en"
    idioma_consulta = "en"


# Perfil no tech en español y vacante en inglés: la consulta en los dos idiomas evita el
# descarte falso ("atención al cliente" ↔ "customer support").
def test_prefiltro_entre_idiomas_con_perfil_no_tech(tmp_path):
    perfil = Perfil.con_ids({
        "skills": [{"nombre": "Atención telefónica"}],
        "experiencias": [{"empresa": "Contacto Sur", "rol": "Operadora de call center"}],
    })
    resultado = _ejecutar(tmp_path, [FixtureSource(), FixtureEnIngles()], perfil=perfil,
                          consulta="atencion al cliente", consulta_en="customer support", dias=30)
    assert {"fixture:011", "fixture:012"} <= set(resultado.metadata["vacante_ids"])


# Restricciones que ya se conocen (modalidad, sueldo) descartan antes de gastar LLM; un dato
# que falta no descarta.
def test_prefiltro_por_modalidad_y_sueldo_conocidos(tmp_path):
    from scout.tools import buscar_vacantes as modulo

    vacantes = {v.id: v for v in FixtureSource().buscar("", max_resultados=50).vacantes}
    solo_hibrido = Preferencias(modalidad=["hibrido"], pais_residencia="AR")
    motivo = modulo.motivo_de_descarte(vacantes["fixture:001"], palabras_perfil=set(), prefs=solo_hibrido, rechazada=False)
    assert motivo.startswith("Modalidad remota")

    con_minimo = Preferencias(sueldo_minimo=5000, moneda="USD", pais_residencia="AR")
    motivo = modulo.motivo_de_descarte(vacantes["fixture:001"], palabras_perfil=set(), prefs=con_minimo, rechazada=False)
    assert "por debajo de tu mínimo" in motivo
    # Sin sueldo publicado no se descarta: es falta de información, no una restricción violada.
    sin_sueldo = next(v for v in vacantes.values() if v.sueldo_min is None and v.sueldo_max is None and not v.cerrada
                      and v.modalidad in (None, "remoto") and (v.paises_elegibles is None or "AR" in v.paises_elegibles))
    assert modulo.motivo_de_descarte(sin_sueldo, palabras_perfil=set(), prefs=con_minimo, rechazada=False) is None
