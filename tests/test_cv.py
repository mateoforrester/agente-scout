import asyncio
import json
from pathlib import Path

from scout.cv.adaptacion import CVGenerado, adaptar_cv, renderizar, validar_cv, validar_edicion
from scout.llm import FakeProvider
from scout.schemas import Perfil
from scout.skills_loader import SkillLoader
from scout.sources import FixtureSource
from scout.tools import ExecutionContext, ToolCall, ToolPolicy, ToolRegistry
from scout.tools.adaptar_cv import crear_adaptar_cv
from scout.memory.vacancy_repo import VacancyRepo

SKILLS = SkillLoader(Path(__file__).resolve().parents[1] / "skills")

PERFIL = Perfil.con_ids({
    "nombre": "Ana Pérez",
    "skills": [{"nombre": "Python"}, {"nombre": "FastAPI"}, {"nombre": "PostgreSQL"}],
    "experiencias": [{
        "empresa": "Acme", "rol": "Backend Developer", "inicio": "2022-03",
        "descripcion": "Participé en el desarrollo de APIs REST con FastAPI y PostgreSQL.",
    }],
    "educacion": [{"institucion": "UBA", "titulo": "Ingeniería en Informática"}],
})

BUENO = {
    "resumen": "Desarrolladora backend con experiencia en APIs REST con Python y FastAPI.",
    "skills_ids": ["skill_python", "skill_fastapi"],
    "experiencias": [{"id": "exp_1", "bullets": ["Desarrollé APIs REST con FastAPI y PostgreSQL"]}],
}
INVENTADO = {**BUENO, "resumen": "Experta en Kubernetes y AWS desde 2015, aumenté la performance 40%."}
APROBADO = json.dumps({"aprobado": True, "observaciones": []})
CON_EXAGERACION = json.dumps({"aprobado": False, "observaciones": [
    {"criterio": 2, "detalle": "Dice 'Desarrollé' y el perfil dice 'Participé'"}]})


# Las empresas, cargos, fechas y nombres de skills salen del perfil, no del modelo.
def test_render_toma_hechos_del_perfil():
    cv = renderizar(CVGenerado(**BUENO), PERFIL, "en")
    assert "### Backend Developer · Acme (2022-03 – present)" in cv.contenido
    assert "Python · FastAPI" in cv.contenido and "## Summary" in cv.contenido
    assert cv.items_usados == ["skill_python", "skill_fastapi", "exp_1", "edu_1"]


# En un CV en inglés, el cargo usa la traducción del modelo y los idiomas una tabla fija.
def test_render_traduce_cargo_e_idiomas():
    perfil = Perfil.con_ids({
        "experiencias": [{"empresa": "XYZ", "rol": "Desarrolladora Junior"}],
        "idiomas": [{"idioma": "Inglés", "nivel": "B2"}, {"idioma": "Español", "nivel": "Nativo"}],
    })
    generado = CVGenerado(
        resumen="Backend developer with Python experience.",
        experiencias=[{"id": "exp_1", "bullets": ["Maintained Django sites"], "rol_traducido": "Junior Developer"}],
    )
    en = renderizar(generado, perfil, "en").contenido
    assert "### Junior Developer · XYZ" in en
    assert "- English (B2)" in en and "- Spanish (Native)" in en
    assert "### Desarrolladora Junior · XYZ" in renderizar(generado, perfil, "es").contenido


# El validador detecta ids inexistentes y tecnologías, años y números que no están en el perfil.
def test_validador_detecta_invenciones():
    problemas = validar_cv(CVGenerado(**{**INVENTADO, "skills_ids": ["skill_python", "skill_kubernetes"]}), PERFIL)
    texto = " | ".join(problemas)
    assert "skill_kubernetes" in texto
    assert "Menciona Kubernetes" in texto and "Menciona AWS" in texto
    assert "año 2015" in texto and "40%" in texto
    assert validar_cv(CVGenerado(**BUENO), PERFIL) == []


# Una edición del usuario con algo fuera del perfil se advierte, no se bloquea.
def test_edicion_del_usuario_solo_advierte():
    assert validar_edicion("Sé Docker y Python", PERFIL) == ["Menciona Docker, que no está en el perfil"]


def _adaptar(respuestas, vacante_id="fixture:001", max_vueltas=2):
    vacante = next(v for v in FixtureSource().buscar("", max_resultados=50).vacantes if v.id == vacante_id)
    provider = FakeProvider(responses=respuestas)
    resultado = asyncio.run(adaptar_cv(provider, SKILLS, PERFIL, vacante, max_vueltas=max_vueltas, retry_base_delay_seconds=0))
    return resultado, provider


# Caso feliz: genera, el validador no encuentra nada y el revisor aprueba en una vuelta.
def test_una_vuelta_si_todo_esta_bien():
    resultado, provider = _adaptar([json.dumps(BUENO), APROBADO])
    assert resultado.problemas_pendientes == [] and resultado.vueltas == 1
    assert len(provider.calls) == 2


# Si el validador encuentra una invención, se regenera con esa lista de problemas.
def test_regenera_si_el_validador_encuentra_invencion():
    resultado, provider = _adaptar([json.dumps(INVENTADO), json.dumps(BUENO), APROBADO])
    assert resultado.problemas_pendientes == []
    assert [h["origen"] for h in resultado.historial] == ["validador", "revisor"]
    assert "Menciona Kubernetes" in provider.calls[1]


# Si el revisor encuentra una exageración, también se corrige.
def test_regenera_si_el_revisor_marca_problemas():
    resultado, _ = _adaptar([json.dumps(BUENO), CON_EXAGERACION, json.dumps(BUENO), APROBADO])
    assert resultado.problemas_pendientes == [] and resultado.vueltas == 2


# Máximo de vueltas: si los problemas persisten, el CV llega igual con el aviso.
def test_maximo_de_vueltas():
    resultado, provider = _adaptar([json.dumps(INVENTADO)], max_vueltas=2)
    assert resultado.vueltas == 3 and resultado.problemas_pendientes
    assert len(provider.calls) == 3  # nunca llegó al revisor: el validador frenó las 3 veces


# El CV sale en el idioma de la vacante.
def test_idioma_de_la_vacante():
    resultado, provider = _adaptar([json.dumps(BUENO), APROBADO], vacante_id="fixture:002")
    assert resultado.cv.idioma == "en" and "## Summary" in resultado.cv.contenido
    assert "Escribí todo en: inglés" in provider.calls[0]


def _registry(tmp_path, respuestas):
    repo = VacancyRepo(tmp_path / "vacancies.sqlite")
    repo.guardar_vacantes(FixtureSource().buscar("", max_resultados=50).vacantes)
    registry = ToolRegistry()
    registry.register(crear_adaptar_cv(
        user_id="user-1", repo=repo, provider=FakeProvider(responses=respuestas),
        skills=SKILLS, cargar_perfil=lambda: PERFIL, retry_base_delay_seconds=0,
    ))
    return repo, registry


def _run(registry, allow_drafts):
    return registry.run(
        ToolCall(tool_name="adaptar_cv", arguments={"vacante_id": "fixture:001"}),
        context=ExecutionContext(user_id="user-1", allow_drafts=allow_drafts),
        policy=ToolPolicy(),
    )


# Sin aprobación humana la tool no se puede ejecutar; con aprobación genera un borrador.
def test_tool_requiere_aprobacion_y_guarda_borrador(tmp_path):
    repo, registry = _registry(tmp_path, [json.dumps(BUENO), APROBADO])

    assert _run(registry, allow_drafts=False).metadata["error_type"] == "unavailable_tool"

    resultado = _run(registry, allow_drafts=True)
    assert resultado.ok and resultado.metadata["cv_version"] == 1
    assert repo.ultimo_cv("user-1", "fixture:001", estado="borrador").version == 1
    assert repo.ultimo_cv("user-1", "fixture:001", estado="final") is None


# --- Validador genérico: sirve para cualquier rubro, sin lista fija de tecnologías ---

PERFIL_CONTABLE = Perfil.con_ids({
    "nombre": "Laura Gómez",
    "skills": [{"nombre": "Excel"}, {"nombre": "Liquidación de sueldos"}],
    "experiencias": [{
        "empresa": "Estudio Ríos", "rol": "Asistente contable", "inicio": "2021-02",
        "descripcion": "Liquidé sueldos de 40 empleados y preparé conciliaciones bancarias en Excel.",
    }],
    "idiomas": [{"idioma": "Inglés", "nivel": "Intermedio"}],
})


# Un CV contable correcto, con frases comunes en español, no genera falsos avisos.
def test_validador_sin_falsos_positivos_en_otro_rubro():
    texto = (
        "Asistente contable con experiencia en liquidación de sueldos y conciliaciones bancarias. "
        "Manejo de Excel e Inglés intermedio. Disponible desde Marzo.\n"
        "- Liquidé sueldos de 40 empleados en Estudio Ríos\n"
        "- Preparé conciliaciones bancarias en Excel"
    )
    assert validar_edicion(texto, PERFIL_CONTABLE) == []


# Detecta herramientas o certificaciones agregadas, también en otros rubros.
def test_validador_detecta_invenciones_en_otro_rubro():
    texto = "Asistente contable certificada en SAP y Tango Gestión. Manejé la facturación con Excel."
    problemas = validar_edicion(texto, PERFIL_CONTABLE)
    assert "Menciona SAP, que no está en el perfil" in problemas
    assert "Menciona Tango, que no está en el perfil" in problemas


# Lo que el CV copia de la vacante y el perfil no tiene se marca si tiene forma de herramienta.
def test_validador_detecta_lo_copiado_de_la_vacante():
    vacante = next(v for v in FixtureSource().buscar("", max_resultados=50).vacantes if "Kubernetes" in v.descripcion)
    vacante = vacante.model_copy(update={"idioma": "es"})
    problemas = validar_edicion("Experiencia con Kubernetes y python", PERFIL, vacante)
    assert any(p.startswith("Menciona Kubernetes") for p in problemas)
    # Con señal fuerte (sigla, mayúscula interna, símbolo) se marca aunque el CV la escriba en minúscula.
    con_sigla = vacante.model_copy(update={"descripcion": vacante.descripcion + " Se valora SAP."})
    assert any(p.startswith("Menciona SAP") for p in validar_edicion("manejo de sap", PERFIL, con_sigla))
    # Si la vacante lo escribe con mayúscula solo al principio y el CV en minúscula, NO se marca:
    # no se distingue "kubernetes" de "plataforma" ("nuestra Plataforma" en la vacante, "plataforma"
    # en el CV daba una falsa alarma). Lo cubre el revisor.
    assert validar_edicion("Experiencia con kubernetes y python", PERFIL, vacante) == []
    plataforma = vacante.model_copy(update={"descripcion": "Sumate a nuestra Plataforma de pagos con Python. " * 3})
    assert validar_edicion("Mantuve la plataforma de pagos con Python", PERFIL, plataforma) == []
    # Limitación documentada: en una vacante en inglés la mayúscula no es señal (los títulos
    # la usan); lo copiado sin forma distintiva lo detecta el revisor, no el código.
    en_ingles = vacante.model_copy(update={"idioma": "en"})
    assert validar_edicion("Experiencia con kubernetes y python", PERFIL, en_ingles) == []
    # El nombre de la empresa de la vacante no es una invención.
    assert validar_edicion(f"Me interesa sumarme a {vacante.empresa}", PERFIL, vacante) == []


# --- Certificaciones y contacto ---

PERFIL_CON_CONTACTO = Perfil.con_ids({
    "nombre": "Laura Gómez",
    "contacto": {"email": "laura@example.com", "telefono": "+54 11 5555-0000", "ciudad": "Rosario"},
    "experiencias": [{"empresa": "Estudio Ríos", "rol": "Asistente contable"}],
    "certificaciones": [{"nombre": "Matrícula de Contadora Pública", "emisor": "CPCE", "anio": 2022}],
})


# El contacto nunca va al modelo; las certificaciones sí (son hechos que el CV puede citar).
def test_contacto_fuera_del_prompt():
    datos = PERFIL_CON_CONTACTO.para_prompt()
    assert "contacto" not in datos and "nombre" not in datos
    assert datos["certificaciones"][0]["id"] == "cert_1"


# El encabezado de contacto y las certificaciones los arma el código desde el perfil.
def test_render_con_contacto_y_certificaciones():
    generado = CVGenerado(resumen="Asistente contable con matrícula vigente.",
                          experiencias=[{"id": "exp_1", "bullets": ["Preparé balances"]}])
    cv = renderizar(generado, PERFIL_CON_CONTACTO, "es").contenido
    assert "laura@example.com · +54 11 5555-0000 · Rosario" in cv
    assert "## Certificaciones\n- Matrícula de Contadora Pública · CPCE (2022)" in cv


# Educación, certificaciones e idiomas no se adaptan: van completos aunque el modelo no los mencione.
def test_educacion_certificaciones_e_idiomas_van_completos():
    perfil = Perfil.con_ids({
        "experiencias": [{"empresa": "IBM", "rol": "Desarrollador", "inicio": "Dic 2021", "fin": "Actualidad"}],
        "educacion": [{"institucion": "UBA", "titulo": "Lic. en Sistemas", "inicio": "2017", "fin": "2022"},
                      {"institucion": "Coderhouse", "titulo": "Data Analytics", "fin": "2023"}],
        "certificaciones": [{"nombre": "AWS Certified Cloud Practitioner", "anio": 2025}],
        "idiomas": [{"idioma": "Inglés", "nivel": "Bilingüe"}],
    })
    generado = CVGenerado(resumen="Desarrollador con experiencia en microservicios.",
                          experiencias=[{"id": "exp_1", "bullets": ["Desarrollé microservicios"]}])
    cv = renderizar(generado, perfil, "es").contenido
    assert "- Lic. en Sistemas · UBA (2017 – 2022)" in cv and "- Data Analytics · Coderhouse (2023)" in cv
    assert "AWS Certified Cloud Practitioner (2025)" in cv and "- Inglés (Bilingüe)" in cv


# En un CV en inglés las fechas se traducen con una tabla fija, sin pasar por el modelo.
def test_fechas_traducidas_en_ingles():
    perfil = Perfil.con_ids({"experiencias": [
        {"empresa": "IBM", "rol": "Desarrollador", "inicio": "Dic 2021", "fin": "Actualidad"},
        {"empresa": "Acme", "rol": "Pasante", "inicio": "marzo 2020", "fin": "nov 2021"},
    ]})
    generado = CVGenerado(resumen="Software developer with microservices experience.",
                          experiencias=[{"id": "exp_1", "bullets": ["Built services"]},
                                        {"id": "exp_2", "bullets": ["Supported the team"]}])
    cv = renderizar(generado, perfil, "en").contenido
    assert "(Dec 2021 – Present)" in cv and "(March 2020 – Nov 2021)" in cv


# Sacar una experiencia deja un hueco en las fechas: el validador lo marca aunque el modelo la omita.
def test_validador_exige_todas_las_experiencias():
    perfil = Perfil.con_ids({"experiencias": [{"empresa": "IBM", "rol": "Desarrollador"},
                                              {"empresa": "Hotel Sur", "rol": "Recepcionista"}]})
    generado = CVGenerado(resumen="Desarrollador con experiencia en microservicios.",
                          experiencias=[{"id": "exp_1", "bullets": ["Desarrollé microservicios"]}])
    problemas = validar_cv(generado, perfil)
    assert problemas == ["Falta la experiencia 'exp_2' (Recepcionista · Hotel Sur): todas las experiencias "
                         "van, las menos relevantes con un solo bullet"]


# Vacante en un idioma que Scout no genera: el CV sale en español y se avisa (no en silencio).
def test_idioma_no_soportado_avisa():
    from scout.cv.adaptacion import idioma_del_cv

    vacante = next(v for v in FixtureSource().buscar("", max_resultados=50).vacantes if v.id == "fixture:001")
    assert idioma_del_cv(vacante) == ("es", None)
    idioma, aviso = idioma_del_cv(vacante.model_copy(update={"idioma": "otro"}))
    assert idioma == "es" and "solo español o inglés" in aviso
    assert "No se pudo detectar" in idioma_del_cv(vacante.model_copy(update={"idioma": None}))[1]

    provider = FakeProvider(responses=[json.dumps(BUENO), APROBADO])
    resultado = asyncio.run(adaptar_cv(provider, SKILLS, PERFIL, vacante.model_copy(update={"idioma": "otro"}),
                                       retry_base_delay_seconds=0))
    assert resultado.cv.idioma == "es" and resultado.avisos == [aviso]


# CV traducido al inglés desde un perfil en español: los títulos en mayúscula no son
# invenciones; una sigla o una herramienta nueva sí.
def test_validador_en_ingles_sin_falsos_positivos_de_titulos():
    perfil = Perfil.con_ids({"skills": [{"nombre": "Java"}],
                             "experiencias": [{"empresa": "IBM", "rol": "Desarrollador de Software",
                                               "descripcion": "Desarrollo de microservicios en Java."}]})
    generado = CVGenerado(resumen="Software Developer focused on Full Stack Development and Reliability with Java.",
                          experiencias=[{"id": "exp_1", "bullets": ["Built Java microservices", "Deployed services on AWS"]}])
    assert validar_cv(generado, perfil, idioma="en") == ["Menciona AWS, que no está en el perfil"]


# Siglas traducidas y compuestos: "AI-driven" no es invención si el perfil dice "IA".
def test_validador_siglas_traducidas():
    perfil = Perfil.con_ids({"experiencias": [{"empresa": "IBM", "rol": "Desarrollador",
                                               "descripcion": "Desarrollos con IA y agentes."}]})
    assert validar_edicion("Developer focused on AI-driven integration.", perfil) == []
    assert validar_edicion("Experiencia con SAP-based sistemas.", perfil) == ["Menciona SAP-based, que no está en el perfil"]


# El código verifica al revisor: una queja de "no está en el perfil" sobre algo que sí está se descarta.
def test_descarta_quejas_falsas_del_revisor():
    from scout.cv.adaptacion import descartar_quejas_falsas

    problemas = [
        "The CV includes 'Python', but the candidate's original profile does not list Python (criterion 1).",
        "The CV lists 'FastAPI' in the skills section, but these are not present in the provided candidate profile.",
        "El CV menciona 'Kubernetes', que no está en el perfil.",
    ]
    assert descartar_quejas_falsas(problemas, PERFIL) == [problemas[2]]


# Las sugerencias del revisor (relevancia, claridad) no disparan otra vuelta.
def test_sugerencias_no_regeneran():
    revision = json.dumps({"aprobado": True, "observaciones": [{"criterio": 3, "detalle": "Destacá más FastAPI"}]})
    resultado, provider = _adaptar([json.dumps(BUENO), revision])
    assert resultado.vueltas == 1 and resultado.sugerencias == ["Destacá más FastAPI"]
    assert len(provider.calls) == 2


# Derivaciones de siglas ("RESTful" de "REST") y sugerencias ya resueltas no hacen ruido.
def test_siglas_derivadas_y_sugerencias_resueltas():
    from scout.cv.adaptacion import descartar_sugerencias_resueltas

    assert validar_edicion("Designed RESTful services and APIs.", PERFIL) == []
    sugerencias = ["Include 'Python' in the skills section.", "Highlight 'AWS' experience."]
    assert descartar_sugerencias_resueltas(sugerencias, "## Skills\nPython · FastAPI") == [sugerencias[1]]



# Si la generación no termina a tiempo, se cancela y no queda ningún borrador "fantasma".
def test_adaptar_cv_corta_sin_dejar_borrador(tmp_path):
    import time

    repo = VacancyRepo(tmp_path / "vacancies.sqlite")
    repo.guardar_vacantes(FixtureSource().buscar("", max_resultados=50).vacantes)
    registry = ToolRegistry()
    registry.register(crear_adaptar_cv(
        user_id="user-1", repo=repo, provider=FakeProvider(responses=[json.dumps(BUENO)], delay_seconds=2.0),
        skills=SKILLS, cargar_perfil=lambda: PERFIL, retry_base_delay_seconds=0, deadline_s=0.3,
    ))
    inicio = time.perf_counter()
    resultado = registry.run(ToolCall(tool_name="adaptar_cv", arguments={"vacante_id": "fixture:001"}),
                             context=ExecutionContext(user_id="user-1", allow_drafts=True), policy=ToolPolicy())
    time.sleep(2.2)  # si siguiera corriendo de fondo, acá ya habría guardado algo
    assert not resultado.ok and resultado.metadata["error_code"] == "timeout"
    assert time.perf_counter() - inicio < 3.5
    assert repo.ultimo_cv("user-1", "fixture:001") is None


# Chequeo estructural de la edición, sin depender del idioma: lo agregado a una sección que sale
# del perfil (Skills, Education…) se avisa aunque la palabra no tenga forma distintiva.
def test_edicion_en_ingles_agrega_habilidades():
    perfil = Perfil.con_ids({"skills": [{"nombre": "Java"}, {"nombre": "React"}],
                             "experiencias": [{"empresa": "IBM", "rol": "Desarrollador"}],
                             "educacion": [{"institucion": "UBA", "titulo": "Lic. en Sistemas"}],
                             "idiomas": [{"idioma": "Inglés", "nivel": "Bilingüe"}]})
    vacante = next(v for v in FixtureSource().buscar("", max_resultados=50).vacantes if v.id == "fixture:001")
    vacante = vacante.model_copy(update={"idioma": "en"})
    contenido = ("# Ana\n\n## Summary\nFull-Stack developer.\n\n## Skills\nDocker · Kubernetes · Java · React\n\n"
                 "## Education\n- Lic. en Sistemas · UBA\n- MBA · Harvard\n\n## Languages\n- English (Bilingual)")
    avisos = validar_edicion(contenido, perfil, vacante)
    assert any('"Docker"' in a for a in avisos) and any('"Kubernetes"' in a for a in avisos)
    assert any('"MBA"' in a for a in avisos)
    assert not any("Java" in a or "React" in a or "English" in a or "Full-Stack" in a for a in avisos)
