import pytest

from scout.agent.contexto import armar_contexto_agente, bloques_de_observaciones

SECCIONES = {
    "skill_titulo": "Skill: busqueda-laboral (v2.0.0)",
    "skill": "# Búsqueda laboral\n1. Buscar. 2. Evaluar.",
    "perfil": '{"skills": ["Python"]}',
    "preferencias": '{"modalidad": ["remoto"]}',
    "vacantes_evaluadas": "- fixture:001: Backend · Andes Labs — EVALUADA, fit 85, avanzar",
    "conversacion_resumen": "Resumen acumulado:\n- user: hola",
    "conversacion_reciente": "- assistant: Te recomiendo Andes Labs",
}


def _obs(tool, contenido, ok=True, **metadata):
    return {"tool": tool, "ok": ok, "content": contenido, "metadata": metadata}


# El texto respeta el orden de C10 p20 aunque la prioridad decida qué entra.
def test_orden_de_las_secciones():
    texto = armar_contexto_agente(secciones=SECCIONES, objetivo="buscame vacantes", observaciones=[])["text"]
    orden = ["## Skill: busqueda-laboral", "## Perfil", "## Preferencias", "## Vacantes evaluadas recientes",
             "## Resumen de la conversación", "## Mensajes recientes", "## Pedido del usuario",
             "## Lo último que pasó en este pedido"]
    posiciones = [texto.index(titulo) for titulo in orden]
    assert posiciones == sorted(posiciones)


# Context rot (C10 p14): las observaciones viejas se compactan, las recientes van completas
# y una decisión del usuario nunca se pierde, aunque sea vieja.
def test_compactacion_conserva_las_decisiones():
    largo = "x" * 400
    observaciones = [
        _obs("proponer_adaptar_cv", "El usuario rechazó adaptar el CV para fixture:001: no me gusta la empresa",
             ok=False, rechazada=True),
        *[_obs("buscar_vacantes", f"Búsqueda {i} {largo}") for i in range(6)],
    ]
    viejas, recientes = bloques_de_observaciones(observaciones)
    assert "no me gusta la empresa" in recientes          # la decisión queda completa
    # 2 viejas recortadas (la decisión, aunque es la más vieja, se saca aparte y va completa)
    assert viejas.count("\n") == 1 and viejas.count("…") == 2
    assert recientes.count(largo) == 4                     # las 4 últimas, completas


# Presupuesto excedido: se descartan secciones opcionales, nunca las obligatorias, y queda registrado.
def test_presupuesto_excedido_descarta_solo_opcionales():
    secciones = {**SECCIONES, "conversacion_resumen": "charla vieja " * 2000, "conversacion_reciente": "mensaje " * 2000}
    contexto = armar_contexto_agente(secciones=secciones, objetivo="buscame vacantes", observaciones=[],
                                     presupuesto_tokens=900, reserva_salida_tokens=100)
    incluidas = {item["name"] for item in contexto["items"]}
    descartadas = {item["name"] for item in contexto["dropped"]}
    assert {"Skill: busqueda-laboral (v2.0.0)", "Perfil", "Pedido del usuario"} <= incluidas
    assert descartadas & {"Resumen de la conversación", "Mensajes recientes"}
    assert contexto["used_input_tokens"] <= contexto["input_budget_tokens"]


# Si ni siquiera entran las obligatorias, falla: es preferible a mandar un contexto roto.
def test_obligatorias_que_no_entran_fallan():
    with pytest.raises(RuntimeError, match="obligatoria"):
        armar_contexto_agente(secciones={**SECCIONES, "skill": "paso del procedimiento " * 300},
                              objetivo="buscame vacantes", observaciones=[],
                              presupuesto_tokens=300, reserva_salida_tokens=50)
