from datetime import timedelta

from scout.memory.store import utc_now
from scout.memory import CandidateMemory
from scout.schemas import Perfil, Preferencias


def _perfil() -> Perfil:
    return Perfil.con_ids({
        "seniority": "semi_senior",
        "skills": [{"nombre": "Python"}, {"nombre": "FastAPI"}],
        "experiencias": [{"empresa": "Acme", "rol": "Backend Developer"}],
    })


def _prefs(**overrides) -> Preferencias:
    data = {
        "modalidad": ["remoto"],
        "sueldo_minimo": 3000,
        "moneda": "USD",
        "pais_residencia": "AR",
        "sectores_evitar": ["fintech"],
    }
    data.update(overrides)
    return Preferencias(**data)


# Sin onboarding no hay perfil: el agente usa esto para pedir el CV en vez de buscar.
def test_sin_onboarding_no_hay_perfil(tmp_path):
    memory = CandidateMemory(tmp_path / "memory.sqlite", "user-1")
    assert memory.cargar_perfil() is None
    assert memory.cargar_preferencias() is None


# La memoria sobrevive a una nueva ejecución (DoD de C10): otra instancia la recupera.
def test_perfil_y_preferencias_sobreviven_a_otra_ejecucion(tmp_path):
    path = tmp_path / "memory.sqlite"
    memory = CandidateMemory(path, "user-1")
    memory.guardar_perfil(_perfil())
    memory.guardar_preferencias(_prefs())

    nueva = CandidateMemory(path, "user-1")
    assert nueva.cargar_perfil() == _perfil()
    assert nueva.cargar_preferencias() == _prefs()


# La memoria de otro user_id no aparece (DoD de C10): el aislamiento lo aplica el store.
def test_memoria_aislada_por_usuario(tmp_path):
    path = tmp_path / "memory.sqlite"
    CandidateMemory(path, "user-1").guardar_preferencias(_prefs())

    otro = CandidateMemory(path, "user-2")
    assert otro.cargar_preferencias() is None
    assert otro.cargar_perfil() is None


# Cambiar una preferencia la reemplaza con supersede y conserva el historial.
def test_cambio_de_preferencia_preserva_historial(tmp_path):
    memory = CandidateMemory(tmp_path / "memory.sqlite", "user-1")
    memory.guardar_preferencias(_prefs())

    escritos = memory.guardar_preferencias(_prefs(modalidad=["remoto", "hibrido"]))

    assert escritos == ["modalidad"]
    assert memory.cargar_preferencias().modalidad == ["remoto", "hibrido"]
    modalidades = [item for item in memory.historial() if item["key"] == "modalidad"]
    assert sorted(item["status"] for item in modalidades) == ["active", "superseded"]


# Volver a guardar lo mismo no genera escrituras: no se llena el historial de ruido.
def test_guardar_lo_mismo_no_reescribe(tmp_path):
    memory = CandidateMemory(tmp_path / "memory.sqlite", "user-1")
    memory.guardar_preferencias(_prefs())
    assert memory.guardar_preferencias(_prefs()) == []


# Un feedback confirmado actualiza una sola preferencia y queda con su procedencia.
def test_preferencia_desde_feedback(tmp_path):
    memory = CandidateMemory(tmp_path / "memory.sqlite", "user-1")
    memory.guardar_preferencias(_prefs())

    memory.actualizar_preferencia("sectores_evitar", ["fintech", "consultoras"])

    assert memory.cargar_preferencias().sectores_evitar == ["fintech", "consultoras"]
    activo = next(
        item for item in memory.historial()
        if item["key"] == "sectores_evitar" and item["status"] == "active"
    )
    assert activo["source"] == "user_feedback"


# Una actualización inválida no deja la memoria en un estado inconsistente.
def test_preferencia_invalida_no_se_escribe(tmp_path):
    memory = CandidateMemory(tmp_path / "memory.sqlite", "user-1")
    memory.guardar_preferencias(_prefs())

    try:
        memory.actualizar_preferencia("sueldo", {"monto": -5, "moneda": "USD"})
    except Exception:
        pass
    else:
        raise AssertionError("Debía rechazar un sueldo negativo")

    assert memory.cargar_preferencias().sueldo_minimo == 3000


# Sueldo y modalidad vencen (TTL): pasado el plazo no se usan y se vuelven a pedir.
def test_preferencias_vencidas_no_se_usan(tmp_path):
    memory = CandidateMemory(tmp_path / "memory.sqlite", "user-1")
    memory.guardar_preferencias(_prefs())

    dentro_de_un_anio = utc_now() + timedelta(days=365)
    vigentes = memory.cargar_preferencias(now=dentro_de_un_anio)

    assert vigentes.sueldo_minimo is None
    assert vigentes.modalidad == []
    assert vigentes.sectores_evitar == ["fintech"]
    assert memory.campos_vencidos(now=dentro_de_un_anio) == ["modalidad", "sueldo"]


# Privacidad: el usuario puede borrar su perfil y preferencias.
def test_borrar_todo(tmp_path):
    memory = CandidateMemory(tmp_path / "memory.sqlite", "user-1")
    memory.guardar_perfil(_perfil())
    memory.guardar_preferencias(_prefs())

    memory.borrar_todo(purgar=True)

    assert memory.cargar_perfil() is None
    assert memory.historial() == []


# El perfil con certificaciones y contacto se guarda y se recupera completo.
def test_perfil_con_certificaciones_y_contacto(tmp_path):
    from scout.memory import CandidateMemory
    from scout.schemas import Perfil

    memoria = CandidateMemory(tmp_path / "memory.sqlite", "user-1")
    perfil = Perfil.con_ids({
        "contacto": {"email": "laura@example.com"},
        "certificaciones": [{"nombre": "Licencia de conducir profesional"}],
    })
    memoria.guardar_perfil(perfil)
    assert memoria.cargar_perfil() == perfil
