from scout.schemas import CVAdaptado, EvaluacionFit, Feedback, ResultadoFit, Vacante
from scout.memory.vacancy_repo import VacancyRepo


def _vacante(vacante_id: str, fuente: str = "himalayas", **overrides) -> Vacante:
    data = {
        "id": vacante_id,
        "fuente": fuente,
        "titulo": "Backend Developer",
        "empresa": "Acme",
        "descripcion": "Python, FastAPI, PostgreSQL.",
    }
    data.update(overrides)
    return Vacante(**data)


def _resultado(vacante_id: str, fit: int) -> ResultadoFit:
    return ResultadoFit(
        vacante_id=vacante_id,
        status="EVALUADA",
        evaluacion=EvaluacionFit(
            fit=fit,
            justificacion="Coincide con el stack del perfil.",
            confianza=0.8,
        ),
        recomendacion="avanzar",
    )


# La misma vacante publicada en dos fuentes no se duplica y conserva la procedencia.
def test_dedupe_entre_fuentes_conserva_procedencia(tmp_path):
    repo = VacancyRepo(tmp_path / "vacancies.sqlite")

    ids, nuevas = repo.guardar_vacantes([
        _vacante("himalayas:1", "himalayas"),
        _vacante("remotive:9", "remotive", titulo="BACKEND developer"),
    ])

    assert ids == ["himalayas:1"]
    assert nuevas == 1
    assert repo.obtener_vacante("himalayas:1").fuentes_duplicadas == ["remotive"]


# Volver a ver la misma publicación refresca los datos sin perder los duplicados.
def test_misma_publicacion_se_refresca(tmp_path):
    repo = VacancyRepo(tmp_path / "vacancies.sqlite")
    repo.guardar_vacantes([_vacante("himalayas:1"), _vacante("remotive:9", "remotive")])

    _, es_nueva = repo.guardar_vacante(_vacante("himalayas:1", sueldo_min=3000, moneda="USD"))

    guardada = repo.obtener_vacante("himalayas:1")
    assert es_nueva is False
    assert guardada.sueldo_min == 3000
    assert guardada.fuentes_duplicadas == ["remotive"]


# Si la API vuelve a traer la vacante sin sueldo, no se pierde el sueldo que encontró
# el análisis profundo, ni la marca de vacante cerrada.
def test_refresco_no_pisa_lo_inferido(tmp_path):
    repo = VacancyRepo(tmp_path / "vacancies.sqlite")
    repo.guardar_vacante(_vacante("v1"))
    enriquecida = repo.obtener_vacante("v1").model_copy(update={
        "sueldo_min": 4000, "sueldo_max": 5000, "moneda": "USD", "campos_inferidos": ["sueldo"], "cerrada": True,
    })
    repo.guardar_vacante(enriquecida)

    repo.guardar_vacante(_vacante("v1", descripcion="Descripción actualizada por la fuente."))

    vacante = repo.obtener_vacante("v1")
    assert (vacante.sueldo_min, vacante.moneda) == (4000, "USD")
    assert vacante.cerrada and vacante.campos_inferidos == ["sueldo"]
    assert vacante.descripcion == "Descripción actualizada por la fuente."


# El historial de evaluaciones se conserva; la última es la vigente.
def test_historial_de_evaluaciones(tmp_path):
    repo = VacancyRepo(tmp_path / "vacancies.sqlite")
    repo.guardar_vacante(_vacante("v1"))
    repo.guardar_evaluacion("user-1", _resultado("v1", 55))
    repo.guardar_evaluacion("user-1", _resultado("v1", 85))

    assert repo.ultima_evaluacion("user-1", "v1").evaluacion.fit == 85
    assert [r.evaluacion.fit for r in repo.historial_evaluaciones("user-1", "v1")] == [55, 85]
    assert repo.ultima_evaluacion("user-2", "v1") is None


# "No me interesa" se guarda como episodio y además marca la vacante como rechazada.
def test_feedback_negativo_marca_rechazo(tmp_path):
    repo = VacancyRepo(tmp_path / "vacancies.sqlite")
    repo.registrar_feedback("user-1", Feedback(vacante_id="v1", interes=False, motivo="es presencial"))
    repo.registrar_feedback("user-1", Feedback(vacante_id="v2", interes=True))

    assert repo.fue_rechazada("user-1", "v1")
    assert not repo.fue_rechazada("user-1", "v2")
    assert not repo.fue_rechazada("user-2", "v1")
    assert [fb.vacante_id for fb in repo.listar_feedback("user-1")] == ["v2", "v1"]


# Las versiones del CV se guardan y se puede pedir la última final.
def test_versiones_del_cv(tmp_path):
    repo = VacancyRepo(tmp_path / "vacancies.sqlite")
    borrador = CVAdaptado(vacante_id="v1", contenido="# CV\nBackend Python...", idioma="es")
    final = borrador.model_copy(update={"version": 2})

    repo.guardar_cv("user-1", borrador, estado="borrador")
    repo.guardar_cv("user-1", final, estado="final")

    assert repo.ultimo_cv("user-1", "v1").version == 2
    assert repo.ultimo_cv("user-1", "v1", estado="borrador").version == 1
    assert repo.ultimo_cv("user-2", "v1") is None


# Una base creada con el schema anterior (sin thread_id ni estados de acción) se migra al abrirla.
def test_migra_una_base_vieja(tmp_path):
    import sqlite3

    from scout.memory.vacancy_repo import VacancyRepo

    path = tmp_path / "vieja.sqlite"
    with sqlite3.connect(path) as conn:
        conn.executescript("""
            CREATE TABLE runs (run_id TEXT PRIMARY KEY, user_id TEXT NOT NULL, objetivo TEXT NOT NULL,
                               created_at TEXT NOT NULL);
            CREATE TABLE acciones (idempotency_key TEXT PRIMARY KEY, user_id TEXT NOT NULL,
                                   resultado_json TEXT NOT NULL, created_at TEXT NOT NULL);
        """)
    repo = VacancyRepo(path)
    repo.registrar_run("u1", "run-1", "buscar", thread_id="thr-1")
    assert repo.thread_de("run-1") == "thr-1"
    assert repo.marcar_intento("u1", "k1") == 1 and repo.estado_accion("k1") == ("attempted", 1)
    assert repo.accion_ejecutada("k1") is None
    assert repo.registrar_accion("u1", "k1", {"ok": True}) and repo.accion_ejecutada("k1") == {"ok": True}


def test_cvs_finales_uno_por_vacante(tmp_path):
    from scout.schemas import CVAdaptado
    from scout.memory.vacancy_repo import VacancyRepo

    repo = VacancyRepo(tmp_path / "v.sqlite")
    for vid, version, estado in [("v1", 1, "final"), ("v1", 2, "final"), ("v2", 1, "borrador"), ("v3", 1, "final")]:
        repo.guardar_cv("u1", CVAdaptado(vacante_id=vid, contenido="CV de prueba suficientemente largo",
                                         idioma="es", version=version), estado=estado)
    assert [(c.vacante_id, c.version) for c in repo.cvs_finales("u1")] == [("v3", 1), ("v1", 2)]
