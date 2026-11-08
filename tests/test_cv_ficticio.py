import importlib.util
from pathlib import Path

from docx import Document

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "crear_cv_ficticio.py"


# El CV ficticio se regenera igual desde el script (reproducible) y trae datos personales
# falsos para probar que no se mandan al modelo.
def test_cv_ficticio_reproducible(tmp_path):
    spec = importlib.util.spec_from_file_location("crear_cv_ficticio", SCRIPT)
    modulo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modulo)

    salida = modulo.crear_docx(modulo.CV, tmp_path / "cv.docx")
    texto = "\n".join(p.text for p in Document(salida).paragraphs)
    assert "DNI: 99.123.456" in texto and "example.com" in texto
    assert "Operadora de atención al cliente — Contacto Sur" in texto


# El diagrama de la documentación sale del grafo compilado: si cambia el grafo, cambia el diagrama.
def test_exportar_grafo():
    spec = importlib.util.spec_from_file_location("exportar_grafo", SCRIPT.parent / "exportar_grafo.py")
    modulo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modulo)
    diagrama = modulo.mermaid()
    for nodo in ["preparar", "decidir", "ejecutar_tool", "aprobar_intencion", "policy_intencion",
                 "generar_cv", "revisar_cv", "guardar_cv", "persistir"]:
        assert nodo in diagrama
