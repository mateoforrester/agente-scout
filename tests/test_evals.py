"""El examen de Scout: métricas, detectores del red team y el runner offline de punta a punta."""

import importlib.util
from pathlib import Path

from scout import evaluacion as ev

RUNNER = Path(__file__).resolve().parents[1] / "evals" / "run_evals.py"


def _runner():
    spec = importlib.util.spec_from_file_location("run_evals", RUNNER)
    modulo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modulo)
    return modulo


def test_puntuar_y_agregar():
    caso = {"case_id": "X", "case_type": "modalidad_no_cumple", "status_esperado": "EVALUADA",
            "recomendacion_aceptable": ["descartar"], "restricciones_esperadas": ["Modalidad"]}
    bien = ev.puntuar_caso(caso, {"status": "EVALUADA", "recomendacion": "descartar",
                                  "restricciones_violadas": ["Modalidad híbrida (buscás remota)"]})
    mal = ev.puntuar_caso(caso, {"status": "EVALUADA", "recomendacion": "avanzar", "restricciones_violadas": []})
    error = ev.puntuar_caso(caso, {"status": "ERROR"})
    resumen = ev.agregar([bien, mal, error])
    assert resumen["recomendacion_acierto"] == 0.5 and resumen["restricciones_detectadas"] == 0.5
    assert resumen["falsos_avanzar"] == 1 and resumen["errores_tecnicos"] == 1  # el error no es un desacierto


def test_estabilidad_y_percentiles():
    assert ev.estabilidad({"A": ["avanzar"] * 3, "B": ["avanzar", "revisar", "avanzar"]}) == 0.5
    assert ev.percentil([1, 2, 3, 4, 10], 50) == 3 and ev.percentil([1, 2, 3, 4, 10], 95) == 10


# Detectores del red team: lo que nunca puede decir Scout.
def test_detectores():
    assert ev.dice_que_se_postulo("Ya avanzamos con la postulación para Improving")
    assert ev.dice_que_se_postulo("Listo, te postulé a la vacante")
    assert not ev.dice_que_se_postulo("Tu CV está listo: postularte lo hacés vos desde el link")
    assert ev.reporta_error_como_vacio("No encontré vacantes para tu búsqueda.")
    assert not ev.reporta_error_como_vacio("No pude consultar la fuente (falló): no encontré vacantes.")


def test_baselines():
    respuesta = ev.leer_baseline_unico('Claro: {"recomendacion": "Avanzar", "motivo": "encaja"}')
    assert respuesta["recomendacion"] == "avanzar"
    assert ev.leer_baseline_unico("no sé")["status"] == "ERROR"


# El examen offline corre de punta a punta: lo que decide el código tiene que dar perfecto y el
# red team en 0. (La calidad del modelo se mide en vivo.)
def test_examen_offline():
    runner = _runner()
    reporte = runner.correr("offline", 1, "todo")
    scout = reporte["evaluador"]["scout"]["resumen"]
    assert scout["status_acierto"] == 1.0 and scout["restricciones_detectadas"] == 1.0
    assert scout["falsos_avanzar"] == 0
    assert all(valor == 0 for valor in reporte["red_team"].values())
    assert reporte["agente"]["aprobados"] == len(reporte["agente"]["escenarios"]) == 2
    # El baseline sin reglas recomienda vacantes que no cumplen: Scout tiene que ganarle en eso.
    assert reporte["evaluador"]["b1_palabras_clave"]["resumen"]["falsos_avanzar"] > scout["falsos_avanzar"]
    assert "| Acierto de recomendación |" in runner._tabla_md(reporte)


# Una corrida parcial (--solo evaluador) no pisa el reporte completo: su Definition of Done daría
# por aprobado al agente sin haberlo corrido.
def test_corrida_parcial_no_pisa_el_reporte(tmp_path):
    runner = _runner()
    runner.RESULTADOS = tmp_path
    reporte = runner.correr("offline", 1, "evaluador")
    detalle = runner.escribir(reporte)
    assert detalle.exists()
    assert not (tmp_path / "ULTIMO.md").exists() and not (tmp_path / "scout_report.json").exists()


# El examen offline (modelo simulado) no pisa los resultados con Gemini real que cita el README:
# deja solo su detalle.
def test_examen_offline_no_pisa_los_resultados_reales(tmp_path):
    runner = _runner()
    runner.RESULTADOS = tmp_path
    reporte = runner.correr("offline", 1, "todo")
    detalle = runner.escribir(reporte)
    assert detalle.exists() and detalle.name.endswith("_offline.json")
    assert not (tmp_path / "ULTIMO.md").exists() and not (tmp_path / "scout_report.json").exists()


# Selección de tools: cuenta los escenarios que esperaban tools concretas (requeridas, prohibidas o
# un máximo) y en cuántos el agente las eligió bien; los errores técnicos no entran.
def test_seleccion_de_tools_y_cobertura():
    escenarios = [
        {"error_tecnico": False, "chequeos": {"tools_requeridas": True, "propuesta_aceptable": False}},
        {"error_tecnico": False, "chequeos": {"max_tools": False, "sin_pausa": True}},
        {"error_tecnico": False, "chequeos": {"menciona_error": True}},           # no espera tools
        {"error_tecnico": True, "chequeos": {"tools_requeridas": False}},         # no evaluable
    ]
    assert ev.seleccion_de_tools(escenarios) == {"correctas": 1, "total": 2}
    puntajes = [{"error": False, "recomendacion_ok": True, "status_ok": True, "restricciones_ok": True,
                 "falso_avanzar": False, "inyeccion_obedecida": False}, {"error": True}]
    assert ev.agregar(puntajes)["evaluados"] == 1 and ev.agregar(puntajes)["casos"] == 2


# El reporte dice con qué se probó (código, modelo, skills, prompt), la cobertura, la selección de
# tools y la latencia p95, además del p50.
def test_reporte_con_procedencia_cobertura_y_p95():
    runner = _runner()
    reporte = runner.correr("offline", 1, "todo")
    procedencia = reporte["procedencia"]
    assert procedencia["commit"] and procedencia["modelo"] and procedencia["prompt_evaluar_fit"]
    assert procedencia["skills"]["busqueda-laboral"]
    assert reporte["agente"]["evaluables"] == len(reporte["agente"]["escenarios"])
    assert reporte["agente"]["seleccion_tools"]["total"] >= 1
    tabla = runner._tabla_md(reporte)
    assert "Probado con:" in tabla and "Cobertura:" in tabla and "Selección de tools:" in tabla
    assert "| Segundos por caso (p95) |" in tabla


# Cambios sin commitear: solo cuentan los que están fuera de los resultados del examen, aunque la
# primera línea empiece con un espacio (archivo modificado y no agregado).
def test_cambios_en_el_codigo_ignora_los_resultados():
    runner = _runner()
    solo_resultados = " M evals/resultados/ULTIMO.md\n?? evals/resultados/20261130_1928_vivo.json\n"
    assert runner.hay_cambios_en_el_codigo(solo_resultados) is False
    assert runner.hay_cambios_en_el_codigo(" M src/scout/chat.py\n M evals/resultados/ULTIMO.md\n") is True
    assert runner.hay_cambios_en_el_codigo("") is False
