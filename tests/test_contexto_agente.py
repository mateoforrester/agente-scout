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


# El texto respeta el orden de las secciones aunque la prioridad decida qué entra.
def test_orden_de_las_secciones():
    texto = armar_contexto_agente(secciones=SECCIONES, objetivo="buscame vacantes", observaciones=[])["text"]
    orden = ["## Skill: busqueda-laboral", "## Perfil", "## Preferencias", "## Vacantes evaluadas recientes",
             "## Resumen de la conversación", "## Mensajes recientes", "## Pedido del usuario",
             "## Lo último que pasó en este pedido"]
    posiciones = [texto.index(titulo) for titulo in orden]
    assert posiciones == sorted(posiciones)


# Context rot: las observaciones viejas se compactan, las recientes van completas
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


# "Adaptame el CV para la de Puerto Sur": el código encuentra la vacante nombrada entre las ya
# evaluadas (por empresa o por puesto), así el agente no depende de leerla bien en la lista.
def test_vacantes_nombradas_por_empresa_o_puesto():
    from scout.agent.contexto import vacantes_nombradas
    from scout.schemas import Vacante

    def v(i, titulo, empresa):
        return Vacante(id=f"f:{i}", fuente="fixture", titulo=titulo, empresa=empresa, descripcion="x")

    vacantes = [v(1, "Representante de Atención al Cliente", "Puerto Sur Servicios"),
                v(2, "Recepcionista", "Hotel Los Álamos"),
                v(3, "Agente de Atención al Cliente", "Andes Labs"),
                v(4, "Backend Developer", "Servicios Integrales")]
    ids = lambda pedido: [x.id for x in vacantes_nombradas(pedido, vacantes)]
    assert ids("adaptame el CV para la de Puerto Sur") == ["f:1"]
    assert ids("adaptame el cv para la de puerto sur") == ["f:1"]           # sin mayúsculas ni tildes
    assert ids("mejorá mi CV para la vacante de recepcionista") == ["f:2"]
    assert ids("adaptame el CV para la de atención al cliente") == ["f:1", "f:3"]  # varias: hay que preguntar
    assert ids("adaptame el CV para la de Andes") == ["f:3"]
    assert ids("adaptame el CV") == []
    assert ids("adaptame el CV para la de servicios") == []                 # palabra genérica: no alcanza
