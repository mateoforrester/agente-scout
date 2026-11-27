from datetime import datetime, timezone

from scout.schemas import Perfil, Preferencias
from scout.sources import FixtureSource, ResultadoFuente
from scout.tools import ExecutionContext, ToolCall, ToolPolicy, ToolRegistry
from scout.tools.buscar_vacantes import crear_buscar_vacantes
from scout.memory.vacancy_repo import VacancyRepo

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


# Si fallan todas, es un error: nunca "no hay vacantes".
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


# Búsqueda con frase larga y 0 resultados: la tool le sugiere al agente usar pocas palabras clave
# (las fuentes buscan todas las palabras a la vez).
def test_pista_cuando_la_consulta_larga_no_trae_nada(tmp_path):
    # Una fuente que responde bien pero sin vacantes (como Get on Board con una frase larga).
    larga = _ejecutar(tmp_path, [FuenteEspia(nombre="getonboard", idioma="es")],
                      consulta="Senior Software Developer Data Engineer ETL Python SQL")
    assert larga.ok and larga.metadata["vacante_ids"] == []
    assert "1 a 3 palabras clave" in larga.content
    corta = _ejecutar(tmp_path / "otra", [FuenteEspia(nombre="getonboard", idioma="es")], consulta="data engineer")
    assert "palabras clave" not in corta.content  # sin resultados, pero ya es corta: no hay pista


# La selección para evaluar alterna fuentes: una fuente con fechas más nuevas no llena los 10
# lugares y deja afuera a la otra.
def test_la_seleccion_alterna_fuentes():
    from datetime import timedelta

    from scout.schemas import Vacante
    from scout.tools.buscar_vacantes import _alternar_fuentes

    def vacante(fuente, n, horas):
        return Vacante(id=f"{fuente}:{n}", fuente=fuente, titulo=f"Data Engineer {n}", empresa="Ficticia",
                       descripcion="Python y SQL. " * 5, publicada_en=AHORA - timedelta(hours=horas))

    nuevas = [vacante("himalayas", i, i) for i in range(12)]          # todas más recientes
    viejas = [vacante("getonboard", i, 100 + i) for i in range(12)]
    orden = sorted(nuevas + viejas, key=lambda v: v.publicada_en, reverse=True)
    primeras = [v.fuente for v in _alternar_fuentes(orden)[:10]]
    assert primeras.count("getonboard") == 5 and primeras.count("himalayas") == 5
    assert [v.id for v in _alternar_fuentes(orden) if v.fuente == "himalayas"][:3] == ["himalayas:0", "himalayas:1", "himalayas:2"]


class FuenteFija:
    """Fuente falsa que devuelve siempre las mismas vacantes."""

    def __init__(self, vacantes, nombre="getonboard"):
        self.nombre, self.idioma_consulta, self.vacantes = nombre, "es", vacantes

    def buscar(self, consulta, *, max_resultados):
        return ResultadoFuente(fuente=self.nombre, ok=True, status="success", vacantes=self.vacantes)

    def close(self):
        pass


def _doce_vacantes():
    """11 nuevas que apenas se relacionan y 1 de hace 5 días que es justo el perfil."""
    from datetime import timedelta

    from scout.schemas import Vacante

    flojas = [Vacante(id=f"getonboard:{i}", fuente="getonboard", titulo=f"Analista de datos {i}", empresa="Ficticia",
                      descripcion="Reportes en Excel; se valora algo de Python. " * 3,
                      publicada_en=AHORA - timedelta(hours=i + 1)) for i in range(11)]
    justa = Vacante(id="getonboard:justa", fuente="getonboard", titulo="Backend Developer Python FastAPI",
                    empresa="Ficticia", descripcion="APIs con Python, FastAPI y Django. " * 3,
                    publicada_en=AHORA - timedelta(days=5))
    return flojas + [justa]


# Con más de 10 que cumplen, se evalúan primero las más parecidas, no las más nuevas
# Las que quedan afuera se informan.
def test_elige_por_parecido_e_informa_pendientes(tmp_path):
    resultado = _ejecutar(tmp_path, [FuenteFija(_doce_vacantes())])
    seleccion, pendientes = resultado.metadata["vacante_ids"], resultado.metadata["pendientes_ids"]
    assert seleccion[0] == "getonboard:justa"
    assert len(seleccion) == 10 and len(pendientes) == 2 and resultado.metadata["pendientes"] == 2
    assert not set(seleccion) & set(pendientes)
    assert "Quedan 2 sin evaluar" in resultado.content and pendientes[0] in resultado.content


# Una búsqueda igual pone primero las que todavía no se evaluaron: no vuelve a elegir las mismas 10.
def test_segunda_busqueda_prioriza_las_no_evaluadas(tmp_path):
    from scout.schemas import EvaluacionFit, ResultadoFit

    repo = VacancyRepo(tmp_path / "vacancies.sqlite")
    primera = _ejecutar(tmp_path, [FuenteFija(_doce_vacantes())], repo=repo)
    for vid in primera.metadata["vacante_ids"]:
        repo.guardar_evaluacion("user-1", ResultadoFit(
            vacante_id=vid, status="EVALUADA", recomendacion="revisar",
            evaluacion=EvaluacionFit(fit=60, justificacion="Encaje medio.", confianza=0.8)))
    segunda = _ejecutar(tmp_path, [FuenteFija(_doce_vacantes())], repo=repo)
    assert segunda.metadata["vacante_ids"][:2] == primera.metadata["pendientes_ids"]
    assert len(segunda.metadata["pendientes_ids"]) == 2


# Las siglas cortas del pedido (AI, ML, UX…) cuentan para el orden: "ai engineer" no puede quedar
# reducido a "engineer" y dejar que el perfil (Java) decida qué se evalúa primero.
def test_las_siglas_cortas_cuentan_para_el_orden():
    from scout.schemas import Vacante
    from scout.tools.buscar_vacantes import _tokens, palabras_de_la_consulta, puntaje_de_relevancia

    assert "ai" in _tokens("Senior Engineer, Data & AI Tools") and "ml" in _tokens("ML Engineer")
    assert {"ai", "engineer"} <= palabras_de_la_consulta("ia engineer", "ai engineer")
    assert "de" not in _tokens("analista de datos")  # las palabras cortas comunes se siguen ignorando

    consulta = palabras_de_la_consulta("ia engineer", "ai engineer")
    perfil = {"java", "typescript", "sql"}
    ia = Vacante(id="h:1", fuente="himalayas", titulo="AI Engineer", empresa="X", descripcion="Modelos y agentes.")
    java = Vacante(id="h:2", fuente="himalayas", titulo="Full-Stack Engineer (Java + TypeScript)", empresa="Y",
                   descripcion="Backend y frontend.")
    assert puntaje_de_relevancia(ia, palabras_perfil=perfil, palabras_consulta=consulta) > \
        puntaje_de_relevancia(java, palabras_perfil=perfil, palabras_consulta=consulta)
