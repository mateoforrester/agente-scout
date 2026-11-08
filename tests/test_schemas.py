import pytest
from pydantic import ValidationError

from scout.schemas import (
    EvaluacionFit,
    Perfil,
    Preferencias,
    ResultadoFit,
    RevisionCV,
    Vacante,
    calcular_dedup_key,
)


def _evaluacion(**overrides) -> EvaluacionFit:
    data = {
        "fit": 80,
        "justificacion": "Stack Python coincide con la experiencia del perfil.",
        "confianza": 0.8,
    }
    data.update(overrides)
    return EvaluacionFit(**data)


# El LLM extrae el CV sin ids: con_ids los genera de forma estable y única,
# porque son la base del validador anti-invención del CV adaptado.
def test_perfil_asigna_ids_estables_y_unicos():
    perfil = Perfil.con_ids({
        "skills": [{"nombre": "Python"}, {"nombre": "Python"}, {"nombre": "FastAPI"}],
        "experiencias": [{"empresa": "Acme", "rol": "Backend Developer"}],
        "idiomas": [{"idioma": "Inglés", "nivel": "B2"}],
    })

    ids = perfil.item_ids()
    assert ids == ["skill_python", "skill_python_2", "skill_fastapi", "exp_1", "idioma_ingles"]
    assert len(ids) == len(set(ids))


# Ids repetidos romperían la trazabilidad del CV: el contrato los rechaza.
def test_perfil_rechaza_ids_duplicados():
    with pytest.raises(ValidationError):
        Perfil(skills=[{"id": "x", "nombre": "Python"}, {"id": "x", "nombre": "Go"}])


# Un sueldo sin moneda no se puede comparar contra la vacante.
def test_preferencias_exigen_moneda_con_sueldo():
    with pytest.raises(ValidationError):
        Preferencias(sueldo_minimo=3000)

    prefs = Preferencias(sueldo_minimo=3000, moneda="USD", pais_residencia="ar")
    assert prefs.pais_residencia == "AR"


# La misma vacante en dos fuentes (con distinta mayúscula o tildes) tiene la misma clave.
def test_dedup_key_normaliza_empresa_y_titulo():
    assert calcular_dedup_key("Acmé SA", "Backend Developer") == calcular_dedup_key(
        "acme sa", "  BACKEND developer "
    )
    vacante = Vacante(id="himalayas:1", fuente="himalayas", titulo="Backend Developer", empresa="Acmé SA")
    assert vacante.dedup_key == calcular_dedup_key("Acme SA", "backend developer")


# Error ≠ falta de información (C13): un ERROR exige mensaje y nunca se recomienda.
def test_resultado_error_no_se_recomienda():
    with pytest.raises(ValidationError):
        ResultadoFit(vacante_id="v1", status="ERROR", recomendacion="descartar")

    with pytest.raises(ValidationError):
        ResultadoFit(vacante_id="v1", status="ERROR", error="timeout", recomendacion="avanzar")

    resultado = ResultadoFit(vacante_id="v1", status="ERROR", error="timeout", recomendacion="revisar")
    assert resultado.evaluacion is None


# Una restricción violada (regla en código) impide recomendar la vacante.
def test_resultado_con_restriccion_violada_no_avanza():
    with pytest.raises(ValidationError):
        ResultadoFit(
            vacante_id="v1",
            status="EVALUADA",
            evaluacion=_evaluacion(),
            restricciones_violadas=["modalidad híbrida"],
            recomendacion="avanzar",
        )


# EVALUADA y FALTA_INFO necesitan la evaluación del modelo como evidencia.
def test_resultado_evaluada_requiere_evaluacion():
    with pytest.raises(ValidationError):
        ResultadoFit(vacante_id="v1", status="EVALUADA", recomendacion="avanzar")


# El revisor del CV no puede rechazar sin decir qué corregir.
def test_revision_rechazada_lista_problemas():
    with pytest.raises(ValidationError):
        RevisionCV(aprobado=False)

    revision = RevisionCV(aprobado=False, observaciones=[{"criterio": 1, "detalle": "Menciona Kubernetes"},
                                                         {"criterio": 3, "detalle": "Destacá FastAPI"}])
    assert revision.problemas == ["Menciona Kubernetes"] and revision.sugerencias == ["Destacá FastAPI"]
