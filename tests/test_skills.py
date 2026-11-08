from pathlib import Path

import pytest

from scout.skills_loader import SkillLoader

SKILLS = SkillLoader(Path(__file__).resolve().parents[1] / "skills")


# El selector de la clase elige la skill por el pedido, de cualquier rubro (C10 p11).
@pytest.mark.parametrize("pedido, esperada", [
    ("buscame vacantes de backend python", "busqueda-laboral"),
    ("hay trabajo de atención al cliente remoto?", "busqueda-laboral"),
    ("Búscame un puesto de analista contable", "busqueda-laboral"),  # con tilde
    ("sí, adaptame el CV para esa", "adaptacion-cv"),
    ("mejorá mi curriculum para la de recepcionista", "adaptacion-cv"),
])
def test_elige_la_skill_por_el_pedido(pedido, esperada):
    seleccion = SKILLS.choose(pedido)
    assert seleccion.selected == esperada and seleccion.reason == "selected"


# Sin señales claras no se adivina: el fallback es explícito y explicable.
def test_fallback_sin_candidatas():
    seleccion = SKILLS.choose("hola, ¿cómo estás?")
    assert seleccion.selected is None and seleccion.reason == "fallback:no_candidate"


def test_fallback_por_empate(tmp_path):
    for nombre in ("skill-a", "skill-b"):
        carpeta = tmp_path / nombre
        carpeta.mkdir()
        (carpeta / "SKILL.md").write_text(
            f"---\nname: {nombre}\ndescription: Prueba.\nmetadata:\n  activation: \"vacante\"\n---\n\n# X\nY\n",
            encoding="utf-8",
        )
    seleccion = SkillLoader(tmp_path).choose("una vacante")
    assert seleccion.selected is None and seleccion.reason == "fallback:ambiguous"
    assert [c["name"] for c in seleccion.candidates] == ["skill-a", "skill-b"]


# Las skills reales cumplen la anatomía de C10: versión, tool hints, recursos que existen,
# ejemplos y frontera ("No usar para").
@pytest.mark.parametrize("nombre", ["busqueda-laboral", "adaptacion-cv"])
def test_anatomia_de_las_skills(nombre):
    skill = SKILLS.load(nombre)
    assert skill["version"] != "sin_version" and skill["tool_hints"]
    assert "## Ejemplos" in skill["instructions"] and "## No usar para" in skill["instructions"]
    for recurso in skill["resources"]:
        assert SKILLS.load_resource(nombre, recurso)


# Los eventos se vacían al leerlos: no se acumulan entre pedidos.
def test_drain_events():
    loader = SkillLoader(SKILLS.root)
    loader.load("busqueda-laboral")
    assert [e["event"] for e in loader.drain_events()][-1] == "skill_body_load"
    assert loader.drain_events() == []
