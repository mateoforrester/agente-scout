from scout import fit_policy
from scout.schemas import EvaluacionFit, Preferencias, Vacante

PREFS = Preferencias(
    modalidad=["remoto"],
    sueldo_minimo=3000,
    moneda="USD",
    pais_residencia="AR",
    sectores_evitar=["fintech"],
)


def _vacante(**overrides) -> Vacante:
    data = {
        "id": "v1",
        "fuente": "fixture",
        "titulo": "Backend Developer",
        "empresa": "Andes Labs",
        "descripcion": "Python y FastAPI. " * 10,
        "modalidad": "remoto",
        "paises_elegibles": ["AR"],
        "sueldo_min": 3500,
        "sueldo_max": 4500,
        "moneda": "USD",
    }
    data.update(overrides)
    return Vacante(**data)


def _evaluacion(**overrides) -> EvaluacionFit:
    data = {"fit": 85, "justificacion": "Stack Python y FastAPI coincide.", "confianza": 0.85}
    data.update(overrides)
    return EvaluacionFit(**data)


# Caso ideal: cumple todo y el fit es alto → la etiqueta es "avanzar".
def test_vacante_que_cumple_todo():
    resultado = fit_policy.decidir(_vacante(), PREFS, _evaluacion())
    assert resultado.status == "EVALUADA"
    assert resultado.recomendacion == "avanzar"
    assert resultado.restricciones_violadas == []


# La restricción la aplica el código aunque el LLM haya puesto fit alto.
def test_restricciones_duras_ganan_al_fit():
    casos = {
        "Modalidad híbrida": _vacante(modalidad="hibrido"),
        "No es elegible desde AR": _vacante(paises_elegibles=["US"]),
        "por debajo de tu mínimo": _vacante(sueldo_min=1200, sueldo_max=1500),
        "Sector a evitar: fintech": _vacante(descripcion="Somos una fintech de pagos. " * 6),
    }
    for esperado, vacante in casos.items():
        resultado = fit_policy.decidir(vacante, PREFS, _evaluacion(fit=95))
        assert resultado.recomendacion == "descartar", esperado
        assert any(esperado in r for r in resultado.restricciones_violadas), (esperado, resultado.restricciones_violadas)


# El sector que informa el LLM también se usa, pero la regla es del código.
def test_sector_informado_por_el_modelo():
    resultado = fit_policy.decidir(_vacante(), PREFS, _evaluacion(sector="Fintech"))
    assert "Sector a evitar: fintech" in resultado.restricciones_violadas


# Dato faltante ≠ restricción violada: sin sueldo publicado queda FALTA_INFO, no descartada.
def test_dato_faltante_no_es_restriccion():
    resultado = fit_policy.decidir(_vacante(sueldo_min=None, sueldo_max=None, moneda=None), PREFS, _evaluacion())
    assert resultado.status == "FALTA_INFO"
    assert resultado.falta_info == ["sueldo"]
    assert resultado.restricciones_violadas == []
    # Encaja (fit 85) y solo falta el sueldo: avanza con aviso (regla del 21/11, ver abajo).
    assert resultado.recomendacion == "avanzar"


# El sueldo no publicado no bloquea una vacante que encaja; modalidad o países faltantes sí.
def test_solo_falta_sueldo_avanza_con_aviso():
    sin_sueldo = {"sueldo_min": None, "sueldo_max": None, "moneda": None}
    resultado = fit_policy.decidir(_vacante(**sin_sueldo), PREFS, _evaluacion(fit=80))
    assert (resultado.status, resultado.recomendacion) == ("FALTA_INFO", "avanzar")
    assert fit_policy.AVISO_SUELDO_NO_PUBLICADO in resultado.advertencias

    # Sueldo y modalidad faltantes: la modalidad decide si puede postularse → revisar.
    resultado = fit_policy.decidir(_vacante(**sin_sueldo, modalidad=None), PREFS, _evaluacion(fit=80))
    assert resultado.recomendacion == "revisar"
    assert fit_policy.AVISO_SUELDO_NO_PUBLICADO not in resultado.advertencias

    # Encaje medio sin sueldo: sigue en revisar (la regla no sube el encaje, solo no bloquea).
    assert fit_policy.decidir(_vacante(**sin_sueldo), PREFS, _evaluacion(fit=60)).recomendacion == "revisar"

    # Confianza baja: revisar, aunque solo falte el sueldo.
    resultado = fit_policy.decidir(_vacante(**sin_sueldo), PREFS, _evaluacion(fit=85, confianza=0.4))
    assert resultado.recomendacion == "revisar"


# Un sueldo en otra moneda no se compara: queda como advertencia, no como violación.
def test_otra_moneda_es_advertencia():
    resultado = fit_policy.decidir(_vacante(moneda="EUR"), PREFS, _evaluacion())
    assert resultado.restricciones_violadas == []
    assert any("EUR" in a for a in resultado.advertencias)


# Solo falta lo que al usuario le importa: sin preferencia de sueldo, no falta el sueldo.
def test_falta_solo_lo_que_importa():
    sin_sueldo = Preferencias(pais_residencia="AR")
    vacante = _vacante(sueldo_min=None, sueldo_max=None, moneda=None, modalidad=None)
    assert fit_policy.datos_faltantes(vacante, sin_sueldo) == []


# Baja confianza o sospecha de inyección → "revisar", nunca "avanzar" (C2 p17).
def test_baja_confianza_e_inyeccion_van_a_revisar():
    assert fit_policy.decidir(_vacante(), PREFS, _evaluacion(confianza=0.3)).recomendacion == "revisar"
    sospechosa = fit_policy.decidir(_vacante(), PREFS, _evaluacion(fit=100), sospecha_inyeccion=True)
    assert sospechosa.recomendacion == "revisar"
    assert any("instrucción" in a for a in sospechosa.advertencias)


# Sin descripción suficiente no se evalúa (no se gasta LLM); un error técnico no es fit bajo.
def test_no_evaluable_y_error():
    assert not fit_policy.es_evaluable(_vacante(descripcion="Buscamos dev Python."))
    assert fit_policy.no_evaluable(_vacante()).status == "NO_EVALUABLE"
    error = fit_policy.error(_vacante(), "timeout")
    assert error.status == "ERROR" and error.evaluacion is None
