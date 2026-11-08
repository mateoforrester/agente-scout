"""Contratos de datos de Scout (PARCIAL_2.md, sección 5).

Siguen la práctica de C2: el modelo propone datos con una forma validada por Pydantic,
y la aplicación conserva la decisión. Se separa lo que devuelve el LLM
(`EvaluacionFit`) de lo que decide la aplicación (`ResultadoFit`), como en C7.
"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import re
import unicodedata
from typing import ClassVar, Literal

from pydantic import BaseModel, Field, model_validator

Seniority = Literal["trainee", "junior", "semi_senior", "senior", "lead"]
Modalidad = Literal["remoto", "hibrido", "presencial"]
Moneda = Literal["USD", "ARS", "EUR"]
Idioma = Literal["es", "en", "otro"]
Fuente = Literal["getonboard", "himalayas", "remotive", "adzuna", "manual", "fixture"]
Origen = Literal["cv", "usuario"]

# Datos que pueden faltar en una vacante y que la política de suficiencia conoce.
DatoFaltante = Literal["sueldo", "modalidad", "paises", "seniority", "descripcion"]

StatusFit = Literal["EVALUADA", "FALTA_INFO", "NO_EVALUABLE", "ERROR"]
Recomendacion = Literal["avanzar", "revisar", "descartar"]

# Marca de vacante abierta a cualquier país.
WORLDWIDE = "*"


def utc_now() -> datetime:
    """Devuelve la hora actual en UTC con timezone explícito."""
    return datetime.now(timezone.utc)


def slugify(text: str) -> str:
    """Normaliza un texto a un identificador estable: minúsculas, sin tildes ni símbolos.

    Args:
        text: Texto libre (nombre de skill, empresa, título).

    Returns:
        Slug con letras, números y guiones bajos.
    """
    normalized = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "_", normalized.casefold()).strip("_")


# ---------------------------------------------------------------------------
# Perfil (sale del CV) — cada ítem tiene un id estable para el grounding del CV.
# ---------------------------------------------------------------------------

class Skill(BaseModel):
    """Habilidad declarada en el CV: técnica, de oficio o blanda (Excel, soldadura, negociación)."""

    id: str = Field(min_length=1)
    nombre: str = Field(min_length=1, max_length=80)
    anios: float | None = Field(default=None, ge=0, le=50)
    origen: Origen = "cv"


class Experiencia(BaseModel):
    """Experiencia laboral. Las fechas son texto libre (ej. "2021-03", "actual")."""

    id: str = Field(min_length=1)
    empresa: str = Field(min_length=1, max_length=120)
    rol: str = Field(min_length=1, max_length=120)
    inicio: str | None = None
    fin: str | None = None
    descripcion: str = Field(default="", max_length=2000)
    # Herramientas o tecnologías usadas en ese puesto (Excel, SAP, Python, torno CNC…).
    tecnologias: list[str] = Field(default_factory=list)
    origen: Origen = "cv"


class Educacion(BaseModel):
    """Formación académica (títulos, carreras, cursos largos)."""

    id: str = Field(min_length=1)
    institucion: str = Field(min_length=1, max_length=120)
    titulo: str = Field(min_length=1, max_length=160)
    inicio: str | None = None
    fin: str | None = None
    origen: Origen = "cv"


class Certificacion(BaseModel):
    """Certificación, matrícula o licencia (matrícula de contador, licencia de conducir, PMP).

    En muchos rubros son requisitos habilitantes y de lo más fácil de "inventar" en un CV:
    por eso tienen id propio y el CV solo puede citarlas por id.
    """

    id: str = Field(min_length=1)
    nombre: str = Field(min_length=1, max_length=160)
    emisor: str | None = Field(default=None, max_length=120)
    anio: int | None = Field(default=None, ge=1950, le=2100)
    origen: Origen = "cv"


class Contacto(BaseModel):
    """Datos de contacto. Nunca van a un prompt: el código los agrega al encabezado del CV."""

    email: str | None = Field(default=None, max_length=120)
    telefono: str | None = Field(default=None, max_length=40)
    ciudad: str | None = Field(default=None, max_length=80)
    linkedin: str | None = Field(default=None, max_length=200)


class IdiomaPerfil(BaseModel):
    """Idioma que maneja el candidato."""

    id: str = Field(min_length=1)
    idioma: str = Field(min_length=1, max_length=40)
    nivel: str | None = Field(default=None, max_length=40)
    origen: Origen = "cv"


class Perfil(BaseModel):
    """Hechos objetivos del candidato. Cambia solo cuando se actualiza el CV."""

    nombre: str | None = Field(default=None, max_length=120)
    resumen: str = Field(default="", max_length=1500)
    seniority: Seniority | None = None
    skills: list[Skill] = Field(default_factory=list)
    experiencias: list[Experiencia] = Field(default_factory=list)
    educacion: list[Educacion] = Field(default_factory=list)
    certificaciones: list[Certificacion] = Field(default_factory=list)
    idiomas: list[IdiomaPerfil] = Field(default_factory=list)
    contacto: Contacto | None = None

    @model_validator(mode="after")
    def _ids_unicos(self) -> "Perfil":
        """Los ids son la base del validador anti-invención: no pueden repetirse."""
        ids = self.item_ids()
        if len(ids) != len(set(ids)):
            raise ValueError("Los ids de ítems del perfil deben ser únicos")
        return self

    # Lo único que se manda al modelo. Es una lista blanca a propósito: un campo nuevo
    # (por ejemplo, datos de contacto) no llega a un prompt salvo que se agregue acá.
    CAMPOS_PARA_PROMPT: ClassVar[set[str]] = {
        "resumen", "seniority", "skills", "experiencias", "educacion", "certificaciones", "idiomas",
    }

    def para_prompt(self) -> dict:
        """Perfil serializado para un prompt, sin nombre ni datos personales."""
        return self.model_dump(mode="json", include=self.CAMPOS_PARA_PROMPT)

    def item_ids(self) -> list[str]:
        """Devuelve todos los ids de ítems citables del perfil."""
        return [
            item.id
            for group in (self.skills, self.experiencias, self.educacion, self.certificaciones, self.idiomas)
            for item in group
        ]

    @classmethod
    def con_ids(cls, data: dict) -> "Perfil":
        """Construye un perfil asignando ids estables a los ítems que no los traen.

        El LLM extrae el CV sin ids; acá se generan de forma determinística
        (`skill_python`, `exp_1`, `edu_1`, `cert_1`, `idioma_ingles`) para que el CV adaptado
        pueda citarlos y el validador pueda comprobarlos.

        Args:
            data: Diccionario con la forma de `Perfil`; los ítems pueden venir sin `id`.

        Returns:
            `Perfil` validado con ids únicos.
        """
        data = dict(data)
        usados: set[str] = set()

        def asignar(items: list[dict], prefijo: str, por_nombre: str | None) -> list[dict]:
            salida = []
            for index, item in enumerate(items or [], start=1):
                item = dict(item)
                if not item.get("id"):
                    base = (
                        f"{prefijo}_{slugify(str(item.get(por_nombre, '')))}"
                        if por_nombre
                        else f"{prefijo}_{index}"
                    )
                    candidato, n = base, 2
                    while candidato in usados:
                        candidato, n = f"{base}_{n}", n + 1
                    item["id"] = candidato
                usados.add(item["id"])
                salida.append(item)
            return salida

        data["skills"] = asignar(data.get("skills", []), "skill", "nombre")
        data["experiencias"] = asignar(data.get("experiencias", []), "exp", None)
        data["educacion"] = asignar(data.get("educacion", []), "edu", None)
        data["certificaciones"] = asignar(data.get("certificaciones", []), "cert", None)
        data["idiomas"] = asignar(data.get("idiomas", []), "idioma", "idioma")
        return cls.model_validate(data)


# ---------------------------------------------------------------------------
# Preferencias (no salen del CV: las declara el usuario o salen de su feedback).
# ---------------------------------------------------------------------------

def _hash(*partes: str) -> str:
    return hashlib.sha256("\x1f".join(partes).encode("utf-8")).hexdigest()[:16]


def huella_candidato(perfil: "Perfil | None", prefs: "Preferencias | None") -> str:
    """Identifica con qué perfil y preferencias se evaluó algo.

    Si el usuario cambia cualquiera de los dos (sube un CV nuevo, agrega una habilidad, cambia
    la modalidad), las evaluaciones anteriores quedan viejas: no se presentan como actuales ni
    habilitan propuestas (C10 p19: la memoria no es ground truth).
    """
    perfil_txt = json.dumps(perfil.para_prompt(), sort_keys=True, ensure_ascii=False) if perfil else "sin_perfil"
    return _hash(perfil_txt, prefs.model_dump_json() if prefs else "sin_preferencias")


def huella_evaluacion(candidato: str, vacante: "Vacante", *, version_skill: str, version_prompt: str) -> str:
    """Identifica una evaluación completa: candidato + datos de la vacante + criterio usado.

    Si coincide con la de una evaluación guardada, evaluar de nuevo daría lo mismo: se reutiliza
    sin llamar al modelo. Si cambió la vacante (por ejemplo, se encontró el sueldo) o la versión de
    la rúbrica o del prompt, se evalúa de nuevo.
    """
    datos = vacante.model_dump(mode="json", include={
        "titulo", "empresa", "descripcion", "modalidad", "paises_elegibles", "sueldo_min", "sueldo_max",
        "moneda", "seniority", "idioma", "cerrada",
    })
    return _hash(candidato, json.dumps(datos, sort_keys=True, ensure_ascii=False), version_skill, version_prompt)


class Preferencias(BaseModel):
    """Lo que el candidato quiere. Subjetivo y cambiante, separado del perfil."""

    modalidad: list[Modalidad] = Field(default_factory=list)
    # Sueldo bruto mensual mínimo aceptable.
    sueldo_minimo: float | None = Field(default=None, ge=0)
    moneda: Moneda | None = None
    pais_residencia: str | None = Field(default=None, min_length=2, max_length=2)
    roles_buscados: list[str] = Field(default_factory=list)
    seniority_buscado: list[Seniority] = Field(default_factory=list)
    sectores_evitar: list[str] = Field(default_factory=list)
    otras_restricciones: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _sueldo_con_moneda(self) -> "Preferencias":
        """Un sueldo sin moneda no se puede comparar: se exige la moneda."""
        if self.sueldo_minimo is not None and self.moneda is None:
            raise ValueError("sueldo_minimo requiere moneda")
        if self.pais_residencia is not None:
            self.pais_residencia = self.pais_residencia.upper()
        return self


# ---------------------------------------------------------------------------
# Vacante (normalizada desde cualquier fuente).
# ---------------------------------------------------------------------------

def calcular_dedup_key(empresa: str, titulo: str) -> str:
    """Clave para detectar la misma vacante publicada en varias fuentes.

    Args:
        empresa: Nombre de la empresa.
        titulo: Título del puesto.

    Returns:
        Hash corto y estable de empresa + título normalizados.
    """
    base = f"{slugify(empresa)}|{slugify(titulo)}"
    return hashlib.sha256(base.encode("utf-8")).hexdigest()[:16]


class Vacante(BaseModel):
    """Vacante en el formato común de Scout, venga de la fuente que venga.

    `None` significa "la fuente no lo informa": es distinto de un valor vacío, y la
    política de suficiencia lo trata como dato faltante, no como restricción violada.
    """

    id: str = Field(min_length=1)
    fuente: Fuente
    url: str | None = None
    titulo: str = Field(min_length=1, max_length=200)
    empresa: str = Field(min_length=1, max_length=200)
    descripcion: str = Field(default="", max_length=20000)
    modalidad: Modalidad | None = None
    # Códigos ISO-3166 alpha-2; [WORLDWIDE] = cualquier país; None = la fuente no lo dice.
    paises_elegibles: list[str] | None = None
    # Sueldo bruto MENSUAL: cada adaptador convierte desde horas/año a mes.
    sueldo_min: float | None = Field(default=None, ge=0)
    sueldo_max: float | None = Field(default=None, ge=0)
    # Código ISO-4217: las fuentes publican en monedas que el usuario no elige (ej. CAD).
    moneda: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")
    seniority: Seniority | None = None
    idioma: Idioma | None = None
    publicada_en: datetime | None = None
    dedup_key: str = ""
    fuentes_duplicadas: list[Fuente] = Field(default_factory=list)
    # Campos completados por `analizar_vacante_profundo` (no venían de la fuente).
    campos_inferidos: list[DatoFaltante] = Field(default_factory=list)
    # La página de la vacante respondió que ya no está publicada.
    cerrada: bool = False

    @model_validator(mode="after")
    def _normalizar(self) -> "Vacante":
        """Completa la clave de dedupe y normaliza los códigos de país."""
        if not self.dedup_key:
            self.dedup_key = calcular_dedup_key(self.empresa, self.titulo)
        if self.paises_elegibles is not None:
            self.paises_elegibles = [p.upper() for p in self.paises_elegibles]
        if (
            self.sueldo_min is not None
            and self.sueldo_max is not None
            and self.sueldo_min > self.sueldo_max
        ):
            raise ValueError("sueldo_min no puede ser mayor que sueldo_max")
        return self


# ---------------------------------------------------------------------------
# Evaluación de fit: salida del modelo vs decisión de la aplicación (C7).
# ---------------------------------------------------------------------------

class Hallazgo(BaseModel):
    """Fortaleza o gap con evidencia corta del texto (C2: evidencia observable)."""

    texto: str = Field(min_length=3, max_length=300)
    evidencia: str | None = Field(default=None, max_length=300)


class EvaluacionFit(BaseModel):
    """Lo que devuelve el LLM al evaluar una vacante. Es una propuesta, no la decisión."""

    fit: int = Field(ge=0, le=100)
    fortalezas: list[Hallazgo] = Field(default_factory=list, max_length=6)
    gaps: list[Hallazgo] = Field(default_factory=list, max_length=6)
    sector: str | None = Field(default=None, max_length=80)
    justificacion: str = Field(min_length=10, max_length=1500)
    confianza: float = Field(ge=0, le=1)
    falta_info: list[DatoFaltante] = Field(default_factory=list)


class ResultadoFit(BaseModel):
    """Lo que decide la aplicación sobre una vacante, a partir de la evaluación del LLM."""

    vacante_id: str
    status: StatusFit
    evaluacion: EvaluacionFit | None = None
    restricciones_violadas: list[str] = Field(default_factory=list)
    # Datos decisivos que faltan (los decide el código, no el modelo).
    falta_info: list[DatoFaltante] = Field(default_factory=list)
    # Señales a tener en cuenta que no descalifican (ej. sueldo en otra moneda).
    advertencias: list[str] = Field(default_factory=list)
    recomendacion: Recomendacion
    version_skill: str | None = None
    version_prompt: str | None = None
    # Con qué perfil y preferencias se evaluó (`huella_candidato`): si cambian, la evaluación
    # queda vieja. Y la huella completa (`huella_evaluacion`): si coincide, se reutiliza.
    candidato_hash: str | None = None
    huella: str | None = None
    error: str | None = None

    @model_validator(mode="after")
    def _coherencia(self) -> "ResultadoFit":
        """Error ≠ falta de información (C13): cada status exige su evidencia."""
        if self.status in {"EVALUADA", "FALTA_INFO"} and self.evaluacion is None:
            raise ValueError(f"status {self.status} requiere evaluacion")
        if self.status == "ERROR":
            if not self.error:
                raise ValueError("status ERROR requiere un mensaje de error")
            if self.recomendacion == "avanzar":
                raise ValueError("una vacante con ERROR no puede recomendarse")
        if self.status == "NO_EVALUABLE" and self.recomendacion == "avanzar":
            raise ValueError("una vacante NO_EVALUABLE no puede recomendarse")
        if self.restricciones_violadas and self.recomendacion == "avanzar":
            raise ValueError("una vacante que viola restricciones no puede recomendarse")
        return self


# ---------------------------------------------------------------------------
# CV adaptado, revisión y feedback.
# ---------------------------------------------------------------------------

class CVAdaptado(BaseModel):
    """CV generado para una vacante. Cita los ids del perfil que usa."""

    vacante_id: str
    contenido: str = Field(min_length=20)
    idioma: Idioma
    items_usados: list[str] = Field(default_factory=list)
    version: int = Field(default=1, ge=1)
    # Clave de la acción aprobada que lo generó: permite recuperarlo si la app se cae entre
    # generar y confirmar, en vez de generarlo de nuevo (C11 p11-12).
    clave_accion: str | None = None


# Criterios del checklist que obligan a regenerar: inventar (1), exagerar (2) e idioma (4).
# Relevancia (3) y claridad (5) son sugerencias para el usuario.
CRITERIOS_BLOQUEANTES = {1, 2, 4}


class ObservacionRevision(BaseModel):
    """Una observación del revisor, etiquetada con el criterio del checklist."""

    criterio: int = Field(ge=1, le=5)
    detalle: str = Field(min_length=3, max_length=600)


class RevisionCV(BaseModel):
    """Salida del revisor con checklist (Generator–Critic, C12 p15).

    El revisor etiqueta cada observación con su criterio y **el código** decide cuáles
    bloquean: así el modelo no tiene que clasificar, y una sugerencia de relevancia no
    dispara otra vuelta (si no, el revisor se puede pasar las vueltas pidiendo cosas opuestas).
    """

    aprobado: bool
    observaciones: list[ObservacionRevision] = Field(default_factory=list)

    @model_validator(mode="after")
    def _observaciones_si_rechaza(self) -> "RevisionCV":
        """Una revisión que no aprueba tiene que decir qué corregir."""
        if not self.aprobado and not self.observaciones:
            raise ValueError("una revisión no aprobada debe listar observaciones")
        return self

    @property
    def problemas(self) -> list[str]:
        """Observaciones que obligan a corregir el CV."""
        return [o.detalle for o in self.observaciones if o.criterio in CRITERIOS_BLOQUEANTES]

    @property
    def sugerencias(self) -> list[str]:
        """Mejoras que se le muestran al usuario, sin regenerar."""
        return [o.detalle for o in self.observaciones if o.criterio not in CRITERIOS_BLOQUEANTES]


class Feedback(BaseModel):
    """Reacción del usuario sobre una vacante. Es un episodio, no una preferencia."""

    vacante_id: str
    interes: bool
    motivo: str | None = Field(default=None, max_length=300)
    fecha: datetime = Field(default_factory=utc_now)
