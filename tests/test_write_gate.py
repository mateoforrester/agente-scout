"""Write Gate medido por separado (C10 p17-18: "medir Write Gate y Retrieve Gate por separado").

Cada caso es un candidato que **no** tiene que llegar a la memoria durable, con el motivo que
explica el rechazo. El último es el que sí pasa.
"""

import pytest

from scout.memory import MemoryCandidate, MemoryScope, MemoryStore, evaluate_write

BASE = {"kind": "preference", "key": "modalidad", "value": ["remoto"], "source": "user_form",
        "confirmed": True, "durable": True}


@pytest.mark.parametrize("cambios, motivo", [
    ({"confirmed": False}, "dato no confirmado"),            # lo inferido del CV sin confirmar
    ({"durable": False}, "dato transitorio"),               # "hoy quiero ver solo remotas"
    ({"key": "gemini_api_token"}, "dato sensible"),          # clave con aspecto de secreto
    ({"key": "password_portal"}, "dato sensible"),
    ({"sensitive": True}, "dato sensible"),                  # marcado sensible por el código
    ({"kind": "tool_result"}, "tipo no apto para memoria estable"),   # resultado crudo de una tool
    ({"kind": "raw_evidence"}, "tipo no apto para memoria estable"),
    ({"persist_allowed": False}, "persistencia no permitida"),
])
def test_write_gate_rechaza(cambios, motivo):
    decision = evaluate_write(MemoryCandidate(**{**BASE, **cambios}))
    assert not decision.accepted and decision.reason == motivo


def test_write_gate_acepta_una_preferencia_confirmada():
    assert evaluate_write(MemoryCandidate(**BASE)).accepted


# Un candidato rechazado no modifica la base: el rechazo es antes de escribir.
def test_rechazo_no_escribe(tmp_path):
    store = MemoryStore(tmp_path / "memory.sqlite")
    scope = MemoryScope(user_id="u1", project_id="scout")
    with pytest.raises(ValueError, match="no confirmado"):
        store.write(scope=scope, candidate=MemoryCandidate(**{**BASE, "confirmed": False}))
    assert store.list_scope(scope, include_inactive=True) == []
