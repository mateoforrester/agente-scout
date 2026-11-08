"""Modo demo sin API key: un LLM simulado para recorrer la app completa offline.

La consigna pide que otra persona pueda clonar el repo y correrlo. Sin `GEMINI_API_KEY`, la app
usa este proveedor (un `FakeProvider` del curso, C3: *"un fake permite probar sin invocar el
modelo real"*) con el `OfflineDecider` y las vacantes ficticias.

No es el agente real: responde JSON válido según qué prompt recibe, con reglas simples
derivadas del propio prompt (por ejemplo, el fit sale de cuántas habilidades del perfil aparecen
en la vacante, y el CV cita los ids reales del perfil). Así la demo también respeta el grounding
y las validaciones. La calidad real se muestra con Gemini.
"""

from __future__ import annotations

import json
import re
import unicodedata

from .llm import FakeProvider
from .schemas import Perfil


def _seccion(prompt: str, nombre: str) -> str:
    """Texto de una sección `## nombre` del prompt (hasta la sección siguiente)."""
    partes = prompt.split(f"## {nombre}\n", 1)
    return partes[1].split("\n## ", 1)[0] if len(partes) == 2 else ""


def _normalizar(texto: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", texto.casefold()) if unicodedata.category(c) != "Mn")


def _json_de(texto: str) -> dict:
    inicio, fin = texto.find("{"), texto.rfind("}")
    try:
        return json.loads(texto[inicio:fin + 1]) if inicio >= 0 else {}
    except json.JSONDecodeError:
        return {}


def _evaluar(prompt: str) -> str:
    perfil = _json_de(_seccion(prompt, "Perfil del candidato"))
    vacante = _normalizar(_seccion(prompt, "Vacante"))
    skills = [s["nombre"] for s in perfil.get("skills", [])]
    coinciden = [s for s in skills if _normalizar(s) in vacante]
    fit = min(92, 40 + 12 * len(coinciden))
    return json.dumps({
        "fit": fit,
        "fortalezas": [{"texto": f"Tiene {s}", "evidencia": s} for s in coinciden[:3]],
        "gaps": [] if coinciden else [{"texto": "Pocas coincidencias con lo que pide la vacante",
                                       "evidencia": "comparación de habilidades"}],
        "sector": None,
        "justificacion": f"Modo demo: {len(coinciden)} habilidades del perfil aparecen en la vacante.",
        "confianza": 0.8 if coinciden else 0.6,
        "falta_info": [],
    }, ensure_ascii=False)


def _generar_cv(prompt: str) -> str:
    perfil = _json_de(_seccion(prompt, "Perfil del candidato (con ids)"))
    experiencias = []
    for exp in perfil.get("experiencias", []):
        primera = re.split(r"(?<=[.!?])\s", exp.get("descripcion") or "")[0].rstrip(".")
        experiencias.append({"id": exp["id"], "bullets": [primera or f"Trabajé como {exp['rol']}"]})
    resumen = perfil.get("resumen") or "Profesional con experiencia en los puestos que se detallan a continuación."
    return json.dumps({
        "resumen": resumen[:880],
        "skills_ids": [s["id"] for s in perfil.get("skills", [])][:8],
        "experiencias": experiencias,
    }, ensure_ascii=False)


def _vacante_manual(prompt: str) -> str:
    texto = _seccion(prompt, "Vacante").replace("<vacante>", "").strip()
    titulo = next((linea.strip() for linea in texto.splitlines() if linea.strip()), "Vacante")[:150]
    return json.dumps({"titulo": titulo, "empresa": None, "modalidad": None, "paises_elegibles": None,
                       "sueldo_min": None, "sueldo_max": None, "moneda": None, "sueldo_mensual": None,
                       "seniority": None})


def _extraer_perfil(prompt: str) -> str:
    """En modo demo, la extracción del CV devuelve el perfil ficticio de ejemplo."""
    return perfil_demo().model_dump_json(exclude={"contacto"})


def responder(prompt: str) -> str:
    """Respuesta simulada según el tipo de llamada (se reconoce por las secciones del prompt)."""
    if "## Checklist" in prompt:
        return json.dumps({"aprobado": True, "observaciones": []})
    if "## Perfil del candidato (con ids)" in prompt:
        return _generar_cv(prompt)
    if "## Rúbrica" in prompt:
        return _evaluar(prompt)
    if "Datos buscados:" in prompt:
        return json.dumps({})  # el análisis profundo no encuentra nada nuevo en la demo
    if "sueldo_mensual" in prompt:
        return _vacante_manual(prompt)
    if "<cv>" in prompt:
        return _extraer_perfil(prompt)
    return json.dumps({})


def proveedor_demo() -> FakeProvider:
    """Proveedor simulado para la app sin API key."""
    return FakeProvider(model="demo-offline", responses=[responder])


def perfil_demo() -> Perfil:
    """Perfil ficticio (el del CV de `scripts/crear_cv_ficticio.py`), para probar sin subir un CV."""
    return Perfil.con_ids({
        "nombre": "Valeria Ficticia Rinaldi",
        "seniority": "semi_senior",
        "resumen": "Profesional de atención al cliente con 4 años de experiencia en canales telefónicos, "
                   "chat y mail. Registro de reclamos y seguimiento hasta su resolución.",
        "contacto": {"email": "valeria.rinaldi@example.com", "ciudad": "CABA"},
        "skills": [{"nombre": "Atención telefónica"}, {"nombre": "Chat y mail"}, {"nombre": "CRM"},
                   {"nombre": "Excel básico"}, {"nombre": "Redacción"}],
        "experiencias": [
            {"empresa": "Contacto Sur", "rol": "Operadora de atención al cliente", "inicio": "2022-03",
             "descripcion": "Atendí consultas de clientes por teléfono y chat. Registré reclamos en el CRM y "
                            "hice el seguimiento hasta resolverlos."},
            {"empresa": "Hotel Los Álamos", "rol": "Recepcionista", "inicio": "2020-01", "fin": "2022-02",
             "descripcion": "Atendí a huéspedes en recepción y por mail, en español e inglés. Gestioné reservas."},
        ],
        "educacion": [{"institucion": "Instituto Ficticio de Formación", "titulo": "Técnica Superior en Turismo",
                       "fin": "2019"}],
        "idiomas": [{"idioma": "Español", "nivel": "Nativo"}, {"idioma": "Inglés", "nivel": "Avanzado"}],
    })
