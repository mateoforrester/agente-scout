"""Onboarding: del archivo del CV a un `Perfil` **borrador** para que el usuario lo confirme.

Pasos (PARCIAL_2.md, sección 2):
1. `leer_cv`: PDF o DOCX → texto. Un PDF escaneado (solo imagen) o un archivo vacío se
   rechaza pidiendo otro archivo: OCR queda fuera de alcance.
2. `extraer_perfil`:
   - Minimiza datos personales antes del modelo (`pii.enmascarar`, C4 p5 y C10 p20).
   - El CV va delimitado como contenido no confiable (C2 p18-21).
   - Salida estructurada validada y reparada una vez (C2 p15, p25-26).
   - El código asigna los ids (`Perfil.con_ids`) y arma el contacto con lo que encontró la
     máscara, sin pasar por el modelo.

El resultado es un borrador: la memoria solo lo guarda cuando el usuario lo confirma en el
formulario (Write Gate, C10). Una inferencia del modelo nunca pisa un dato confirmado.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from pydantic import BaseModel, Field

from .context import ContextBuilder
from .llm import LLMProvider
from .llm.structured import generate_structured, schema_para_prompt
from .pii import enmascarar
from .schemas import Contacto, Perfil, Seniority
from .security import REGLA_DATOS_NO_INSTRUCCIONES, delimitar, limpiar_texto, looks_like_instruction_injection

PROMPT_VERSION = "extraer_perfil/v1"
# Menos texto que esto no alcanza para un CV: casi siempre es un PDF escaneado o vacío.
MIN_CARACTERES = 200


class CVIlegibleError(Exception):
    """El archivo no tiene texto extraíble (escaneado, vacío o formato no soportado)."""


def leer_cv(path: str | Path) -> str:
    """Extrae el texto de un CV en PDF, DOCX o TXT.

    Raises:
        CVIlegibleError: Formato no soportado o sin texto suficiente.
    """
    path = Path(path)
    sufijo = path.suffix.lower()
    try:
        texto = _texto_del_archivo(path, sufijo)
    except CVIlegibleError:
        raise
    except Exception as exc:  # archivo roto o no es lo que dice su extensión
        raise CVIlegibleError("No pude abrir el archivo: puede estar dañado. Probá exportarlo de nuevo a PDF o DOCX.") from exc
    if len(texto.strip()) < MIN_CARACTERES:
        raise CVIlegibleError(
            "No pude leer texto del archivo. Si es un PDF escaneado (una imagen), subí una versión "
            "con texto seleccionable o un DOCX."
        )
    return texto


def _texto_del_archivo(path: Path, sufijo: str) -> str:
    if sufijo == ".pdf":
        from pypdf import PdfReader

        texto = "\n".join(page.extract_text() or "" for page in PdfReader(path).pages)
    elif sufijo == ".docx":
        from docx import Document

        doc = Document(path)
        partes = [p.text for p in doc.paragraphs]
        partes += [celda.text for tabla in doc.tables for fila in tabla.rows for celda in fila.cells]
        texto = "\n".join(partes)
    elif sufijo == ".txt":
        texto = path.read_text(encoding="utf-8")
    else:
        raise CVIlegibleError(f"Formato no soportado ({sufijo or 'sin extensión'}): subí un PDF o un DOCX.")
    return texto


# -- Lo que devuelve el modelo: hechos del CV, sin ids ni datos personales -----

class SkillExtraida(BaseModel):
    nombre: str = Field(min_length=1, max_length=80)
    anios: float | None = Field(default=None, ge=0, le=50)


class ExperienciaExtraida(BaseModel):
    empresa: str = Field(min_length=1, max_length=120)
    rol: str = Field(min_length=1, max_length=120)
    inicio: str | None = None
    fin: str | None = None
    descripcion: str = Field(default="", max_length=2000)
    tecnologias: list[str] = Field(default_factory=list)


class EducacionExtraida(BaseModel):
    institucion: str = Field(min_length=1, max_length=120)
    titulo: str = Field(min_length=1, max_length=160)
    inicio: str | None = None
    fin: str | None = None


class CertificacionExtraida(BaseModel):
    nombre: str = Field(min_length=1, max_length=160)
    emisor: str | None = None
    anio: int | None = Field(default=None, ge=1950, le=2100)


class IdiomaExtraido(BaseModel):
    idioma: str = Field(min_length=1, max_length=40)
    nivel: str | None = None


class PerfilExtraido(BaseModel):
    """Forma de la salida del modelo al leer un CV."""

    nombre: str | None = None
    resumen: str = Field(default="", max_length=1500)
    seniority: Seniority | None = None
    skills: list[SkillExtraida] = Field(default_factory=list)
    experiencias: list[ExperienciaExtraida] = Field(default_factory=list)
    educacion: list[EducacionExtraida] = Field(default_factory=list)
    certificaciones: list[CertificacionExtraida] = Field(default_factory=list)
    idiomas: list[IdiomaExtraido] = Field(default_factory=list)
    ciudad: str | None = Field(default=None, max_length=80)


INSTRUCCIONES = """Leé el CV y extraé los hechos del candidato con la forma pedida. Sirve para cualquier rubro
(administración, salud, comercio, oficios, tecnología, educación…).

Reglas:
- Extraé solo lo que el CV dice. Si un dato no está, dejalo vacío o null. No completes ni deduzcas.
- `skills`: habilidades, herramientas y conocimientos explícitos (Excel, atención telefónica, SAP,
  soldadura, Python…). Una por elemento, con el nombre como aparece.
- `experiencias`: una por puesto, con empresa, cargo, fechas como aparecen y la descripción del CV.
  En `tecnologias` van las herramientas que el CV asocia a ese puesto.
- `certificaciones`: certificaciones, matrículas y licencias (no los títulos de estudio, que van
  en `educacion`).
- `seniority`: solo si el CV lo deja claro (cargo con "Senior", "Jr", "Líder", o años de
  experiencia en el rol). Si no, null.
- Los marcadores como [EMAIL], [TELEFONO] o [DNI] reemplazan datos personales: ignoralos.
- `ciudad`: solo si aparece explícita."""

SYSTEM = (
    "Extraés información estructurada de CVs. Respondés solo con JSON válido que cumple el "
    "schema pedido. " + REGLA_DATOS_NO_INSTRUCCIONES
)


@dataclass
class ResultadoExtraccion:
    """Perfil borrador + lo que el usuario tiene que saber antes de confirmar."""

    perfil: Perfil
    datos_personales_ocultados: dict[str, int]
    advertencias: list[str] = field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0


def armar_prompt(texto_enmascarado: str) -> str:
    builder = ContextBuilder(total_budget_tokens=12000, reserve_output_tokens=3000)
    builder.add("Instrucciones", INSTRUCCIONES, priority=10, required=True)
    builder.add("CV", delimitar("cv", texto_enmascarado), priority=9, required=True, max_tokens=6000)
    builder.add("Formato de salida", f"Devolvé SOLO un JSON que cumpla este schema:\n{schema_para_prompt(PerfilExtraido)}",
                priority=10, required=True)
    return builder.build()["text"]


async def extraer_perfil(
    provider: LLMProvider,
    texto_cv: str,
    *,
    timeout_seconds: float = 40.0,
    max_retries: int = 2,
    retry_base_delay_seconds: float = 0.25,
) -> ResultadoExtraccion:
    """Convierte el texto de un CV en un `Perfil` borrador.

    Args:
        provider: LLM (Gemini o fake).
        texto_cv: Texto del CV (de `leer_cv`).

    Returns:
        `ResultadoExtraccion` con el perfil (ids asignados por código) y qué datos se ocultaron.
    """
    enmascarado = enmascarar(limpiar_texto(texto_cv))
    advertencias = []
    if looks_like_instruction_injection(enmascarado.texto):
        advertencias.append("El CV contiene texto que parece una instrucción para el modelo: se ignoró.")

    salida = await generate_structured(
        provider,
        armar_prompt(enmascarado.texto),
        PerfilExtraido,
        system=SYSTEM,
        timeout_seconds=timeout_seconds,
        max_retries=max_retries,
        base_delay_seconds=retry_base_delay_seconds,
    )
    extraido = salida.value
    contacto = Contacto(
        email=enmascarado.primero("email"),
        telefono=enmascarado.primero("telefono"),
        linkedin=enmascarado.primero("linkedin"),
        ciudad=extraido.ciudad,
    )
    datos = extraido.model_dump(exclude={"ciudad"})
    datos["contacto"] = contacto if any(contacto.model_dump().values()) else None
    perfil = Perfil.con_ids(datos)

    if not perfil.experiencias:
        advertencias.append("No encontré experiencias laborales: revisalas en el formulario.")
    if not perfil.skills:
        advertencias.append("No encontré habilidades: agregalas en el formulario.")
    return ResultadoExtraccion(
        perfil=perfil,
        datos_personales_ocultados=enmascarado.conteo(),
        advertencias=advertencias,
        input_tokens=salida.input_tokens,
        output_tokens=salida.output_tokens,
    )


def diferencias_de_perfil(actual: Perfil, nuevo: Perfil) -> list[str]:
    """Qué cambia si el usuario reemplaza su perfil confirmado por el de un CV nuevo.

    Una extracción nueva nunca pisa el perfil confirmado en silencio (C10 p19: ante una
    contradicción, no fusionar en silencio y elevar la incertidumbre): la interfaz muestra estas
    diferencias y el usuario decide.

    Returns:
        Lista de cambios legibles ("Experiencia nueva: …", "Ya no aparece la habilidad: …").
    """
    def clave(texto: str) -> str:
        return " ".join(str(texto).casefold().split())

    cambios: list[str] = []
    grupos = [
        ("habilidad", lambda p: {clave(s.nombre): s.nombre for s in p.skills}),
        ("experiencia", lambda p: {clave(f"{e.rol} · {e.empresa}"): f"{e.rol} · {e.empresa}" for e in p.experiencias}),
        ("educación", lambda p: {clave(f"{e.titulo} · {e.institucion}"): f"{e.titulo} · {e.institucion}"
                                 for e in p.educacion}),
        ("certificación", lambda p: {clave(c.nombre): c.nombre for c in p.certificaciones}),
        ("idioma", lambda p: {clave(i.idioma): f"{i.idioma}" + (f" ({i.nivel})" if i.nivel else "") for i in p.idiomas}),
    ]
    for nombre, items in grupos:
        antes, despues = items(actual), items(nuevo)
        cambios += [f"Nueva {nombre}: {despues[k]}" for k in despues if k not in antes]
        cambios += [f"Ya no aparece la {nombre}: {antes[k]}" for k in antes if k not in despues]
    if actual.seniority != nuevo.seniority and nuevo.seniority is not None:
        cambios.append(f"Seniority: {actual.seniority or 'sin definir'} → {nuevo.seniority}")
    if clave(actual.resumen) != clave(nuevo.resumen) and nuevo.resumen:
        cambios.append("Cambió el resumen")
    return cambios
