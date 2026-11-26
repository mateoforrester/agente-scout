"""Adaptación del CV a una vacante, con anti-invención en tres capas.

1. **Grounding por construcción**: el modelo no escribe el CV entero. Devuelve una
   estructura (`CVGenerado`) que cita ids del perfil, y el código arma el CV tomando
   empresas, cargos, fechas y nombres de skills **del perfil**. Esos datos no pueden ser
   inventados porque nunca salen del modelo.
2. **Validador en código**: ids citados ⊆ perfil, y en el texto libre
   (resumen y bullets) no aparecen términos distintivos (herramientas, siglas,
   certificaciones, nombres propios), años ni porcentajes que no estén en el perfil. Sirve
   para cualquier rubro: no depende de una lista fija de tecnologías.
3. **Revisor con checklist** (patrón Generator–Critic): una segunda llamada revisa
   exageraciones y relevancia. Si encuentra problemas, se regenera con esa lista, con un
   máximo de vueltas; si persisten, el CV llega al usuario con el aviso.

La última palabra es del usuario (HITL 2). Si edita y agrega algo fuera del perfil,
`validar_edicion` lo advierte pero no lo bloquea.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import difflib
import json
import re
import unicodedata

from pydantic import BaseModel, Field

from ..context import ContextBuilder
from ..llm import LLMProvider
from ..llm.structured import generate_structured, schema_para_prompt
from ..schemas import CVAdaptado, Idioma, Perfil, RevisionCV, Vacante, slugify
from ..security import REGLA_DATOS_NO_INSTRUCCIONES, delimitar
from ..skills_loader import SkillLoader

SKILL = "adaptacion-cv"
PROMPT_VERSION = "adaptar_cv/v2"

# Palabras que van con mayúscula sin ser nombres propios de herramientas o certificaciones:
# meses, días e idiomas. El validador no las marca como posibles invenciones.
_PALABRAS_COMUNES = {
    "enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre",
    "setiembre", "octubre", "noviembre", "diciembre", "january", "february", "march", "april",
    "may", "june", "july", "august", "september", "october", "november", "december",
    "lunes", "martes", "miercoles", "jueves", "viernes", "sabado", "domingo", "monday",
    "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday",
}

# Traducción fija de idiomas y niveles frecuentes (no depende del modelo).
_IDIOMAS_EN = {
    "ingles": "English", "espanol": "Spanish", "castellano": "Spanish", "portugues": "Portuguese",
    "frances": "French", "aleman": "German", "italiano": "Italian", "nativo": "Native",
    "nativa": "Native", "basico": "Basic", "intermedio": "Intermediate", "avanzado": "Advanced",
    "bilingue": "Bilingual",
}


def _traducir_idioma(texto: str | None, idioma: Idioma) -> str | None:
    if texto is None or idioma != "en":
        return texto
    return _IDIOMAS_EN.get(slugify(texto), texto)


_TITULOS = {
    "es": {"resumen": "Resumen", "skills": "Habilidades", "experiencia": "Experiencia",
           "educacion": "Educación", "certificaciones": "Certificaciones", "idiomas": "Idiomas",
           "actual": "actual"},
    "en": {"resumen": "Summary", "skills": "Skills", "experiencia": "Experience",
           "educacion": "Education", "certificaciones": "Certifications", "idiomas": "Languages",
           "actual": "present"},
}


class ExperienciaAdaptada(BaseModel):
    """Bullets reescritos para una experiencia del perfil (citada por id)."""

    id: str
    bullets: list[str] = Field(min_length=1, max_length=5)
    # Traducción del cargo cuando el CV va en otro idioma (traducir no es inventar).
    rol_traducido: str | None = Field(default=None, max_length=120)


class CVGenerado(BaseModel):
    """Lo que devuelve el modelo: selección y redacción, siempre citando ids del perfil.

    El modelo solo decide lo que se adapta: el resumen, qué habilidades mostrar y en qué
    orden, y los bullets de cada experiencia. Educación, certificaciones e idiomas no se
    adaptan: el código los copia completos del perfil (son hechos fijos y cortos).
    """

    resumen: str = Field(min_length=20, max_length=900)
    skills_ids: list[str] = Field(default_factory=list)
    experiencias: list[ExperienciaAdaptada] = Field(default_factory=list)


@dataclass
class ResultadoAdaptacion:
    """CV adaptado generado + lo que quedó sin resolver + costo."""

    cv: CVAdaptado
    problemas_pendientes: list[str]
    vueltas: int
    input_tokens: int = 0
    output_tokens: int = 0
    historial: list[dict] = field(default_factory=list)
    # Avisos para el usuario que no son problemas del CV (por ejemplo, el idioma elegido).
    avisos: list[str] = field(default_factory=list)
    # Mejoras de relevancia o claridad que propuso el revisor (no bloquean).
    sugerencias: list[str] = field(default_factory=list)


def idioma_del_cv(vacante: Vacante) -> tuple[Idioma, str | None]:
    """Idioma en que se genera el CV y, si no es el de la vacante, el aviso para el usuario.

    Scout genera en español o inglés. Si la vacante está en otro idioma o no se pudo
    detectar, se genera en español y se avisa: no se elige en silencio.
    """
    if vacante.idioma in ("es", "en"):
        return vacante.idioma, None
    if vacante.idioma == "otro":
        return "es", "La vacante está en un idioma que Scout no genera (solo español o inglés): el CV quedó en español."
    return "es", "No se pudo detectar el idioma de la vacante: el CV quedó en español."


# ---------------------------------------------------------------------------
# Validación en código
# ---------------------------------------------------------------------------

def _normalizar(texto: str) -> str:
    """Minúsculas y sin tildes, para comparar "Inglés" con "ingles"."""
    sin_tildes = "".join(c for c in unicodedata.normalize("NFD", texto) if unicodedata.category(c) != "Mn")
    return sin_tildes.casefold()


# Los idiomas y niveles también van con mayúscula ("Inglés", "English", "Native").
_PALABRAS_COMUNES |= set(_IDIOMAS_EN) | {_normalizar(v) for v in _IDIOMAS_EN.values()}


def _texto_del_perfil(perfil: Perfil) -> str:
    # El perfil completo (incluido el nombre): es una comparación local, no un prompt.
    return _normalizar(json.dumps(perfil.model_dump(mode="json"), ensure_ascii=False))


_PALABRA = re.compile(r"[^\W_][\w.#+'-]*[\w#+]|[^\W_]")
_INICIO_DE_FRASE = ".!?:;\n·|"


def _es_distintivo(palabra: str, inicio_de_frase: bool, mayuscula_inicial: bool = True) -> bool:
    """¿Tiene forma de herramienta, sigla, certificación o nombre propio?

    - Mayúsculas internas (FastAPI, iOS), sigla (SAP, AWS, ISO) o símbolos (C#, C++, Node.js).
    - Palabra con mayúscula inicial que no está al principio de una frase (Kubernetes,
      Salesforce). Esta señal se apaga en inglés, donde los títulos van con mayúscula
      ("Full Stack Developer") y un CV traducido la dispararía en falso.
    """
    letras = [c for c in palabra if c.isalpha()]
    if len(letras) < 2 or _normalizar(palabra) in _PALABRAS_COMUNES:
        return False
    if any(c.isupper() for c in palabra[1:]) or any(c in "#+" for c in palabra) or (
        "." in palabra.strip(".") and palabra[0].isalpha()
    ):
        return True
    return mayuscula_inicial and palabra[0].isupper() and not inicio_de_frase


def terminos_distintivos(texto: str, *, mayuscula_inicial: bool = True) -> set[str]:
    """Términos con forma de nombre propio, herramienta o sigla dentro de un texto."""
    terminos = set()
    for match in _PALABRA.finditer(texto):
        palabra = match.group().strip(".'-")
        anterior = texto[: match.start()].rstrip(" \t-*#•>")
        inicio = not anterior or anterior[-1] in _INICIO_DE_FRASE
        if palabra and _es_distintivo(palabra, inicio, mayuscula_inicial):
            terminos.add(palabra)
    return terminos


# Siglas que cambian al traducir entre español e inglés (traducir no es inventar).
_SIGLAS_EQUIVALENTES = {
    "ai": "ia", "ia": "ai", "it": "ti", "ti": "it", "hr": "rrhh", "rrhh": "hr", "db": "bd",
    "bd": "db", "ml": "aa", "un": "onu", "onu": "un", "eu": "ue", "ue": "eu", "ceo": "ceo",
}


def _esta_en_el_perfil(termino: str, perfil_txt: str) -> bool:
    """¿El término (o su traducción, o su parte distintiva si es compuesto) está en el perfil?

    - Comparación amplia: "API" está si el perfil dice "APIs".
    - Siglas traducidas: "AI" está si el perfil dice "IA".
    - Compuestos con guion ("AI-driven"): alcanza con que sus partes distintivas estén.
    - Sigla con terminación ("RESTful", "APIs", "PDFs"): alcanza con la sigla base ("REST").
    """
    clave = _normalizar(termino)
    if clave in perfil_txt:
        return True
    base = re.fullmatch(r"([A-Z]{2,})[a-z]{1,4}", termino)
    if base and re.search(rf"\b{re.escape(base.group(1).casefold())}", perfil_txt):
        return True
    equivalente = _SIGLAS_EQUIVALENTES.get(clave)
    if equivalente and re.search(rf"\b{re.escape(equivalente)}\b", perfil_txt):
        return True
    if "-" in termino:
        partes = [p for p in termino.split("-") if p]
        distintivas = [p for p in partes if _es_distintivo(p, inicio_de_frase=True)]
        # Un compuesto de palabras comunes ("Full-Stack", "Front-End") no es una invención.
        return all(_esta_en_el_perfil(p, perfil_txt) for p in distintivas)
    return False


def _senal_fuerte(palabra: str) -> bool:
    """Distintiva por algo más que la mayúscula inicial: sigla, mayúscula interna o símbolo (SAP, FastAPI, C#)."""
    return any(c.isupper() for c in palabra[1:]) or any(c in "#+" for c in palabra) or (
        "." in palabra.strip(".") and palabra[0].isalpha())


def _contiene_tal_cual(termino: str, texto: str) -> bool:
    """El texto usa el término con las mismas mayúsculas ("Salesforce", no "salesforce")."""
    return re.search(rf"(?<![\w.#+]){re.escape(termino)}(?![\w#+])", texto) is not None


def _contiene_palabra(termino: str, texto_normalizado: str) -> bool:
    return re.search(rf"(?<![\w.#+]){re.escape(_normalizar(termino))}(?![\w#+])", texto_normalizado) is not None


def validar_texto(texto: str, perfil: Perfil, vacante: Vacante | None = None, idioma: Idioma = "es") -> list[str]:
    """Busca en un texto libre términos, años y porcentajes que no estén en el perfil.

    Dos fuentes de términos sospechosos:
    1. Los términos distintivos del propio texto (por forma: siglas, mayúsculas, símbolos).
    2. Los términos distintivos de la vacante que el texto copió, aunque estén en minúscula
       (la invención más común es "completar" con lo que pide la vacante).
    Un término está en el perfil si aparece en cualquier parte de él (comparación amplia,
    para no marcar "API" cuando el perfil dice "APIs"). En un CV en inglés (traducido de un
    perfil en español) la mayúscula inicial no cuenta como señal. Lo que este chequeo no
    detecta lo cubre el revisor con checklist.
    """
    mayuscula = idioma != "en"
    perfil_txt = _texto_del_perfil(perfil)
    texto_norm = _normalizar(texto)
    # Nombrar a la empresa de la vacante no es inventar.
    empresa = {_normalizar(m.group()) for m in _PALABRA.finditer(vacante.empresa)} if vacante else set()

    candidatos = terminos_distintivos(texto, mayuscula_inicial=mayuscula)
    if vacante is not None:
        candidatos |= {
            t for t in terminos_distintivos(f"{vacante.titulo}\n{vacante.descripcion}", mayuscula_inicial=mayuscula)
            if _contiene_palabra(t, texto_norm) and (_senal_fuerte(t) or _contiene_tal_cual(t, texto))
        }
    vistos, problemas = set(), []
    for termino in sorted(candidatos, key=str.casefold):
        clave = _normalizar(termino)
        if clave in vistos or clave in empresa or _esta_en_el_perfil(termino, perfil_txt):
            continue
        vistos.add(clave)
        problemas.append(f"Menciona {termino}, que no está en el perfil")

    for anio in sorted(set(re.findall(r"\b(?:19|20)\d{2}\b", texto))):
        if anio not in perfil_txt:
            problemas.append(f"Menciona el año {anio}, que no está en el perfil")
    for numero in sorted(set(re.findall(r"\b\d+\s?%", texto))):
        if numero.replace(" ", "") not in perfil_txt.replace(" ", ""):
            problemas.append(f"Menciona {numero}, un número que no está en el perfil")
    return problemas


_ENTRE_COMILLAS = re.compile(r"[\'\"‘’“”«»]([^\'\"‘’“”«»]{2,60})[\'\"‘’“”«»]")
_DICE_QUE_NO_ESTA = re.compile(
    r"no (?:est[aá]n?|figuran?|aparecen?) en el perfil"
    r"|not (?:present|listed|found|included|mentioned)?\s*(?:in|on)?\s*(?:the|this)?\s*(?:\w+\s){0,3}profile"
    r"|(?:profile|perfil) does(?:n't| not) (?:list|include|mention|contain)|criteri(?:on|o) 1",
    re.IGNORECASE,
)


def descartar_quejas_falsas(problemas: list[str], perfil: Perfil) -> list[str]:
    """El código verifica al revisor: si dice que algo no está en el perfil y sí está, la queja se descarta.

    El revisor es un modelo y puede equivocarse (por ejemplo, decir que "React" no está
    cuando es una habilidad del perfil). Esa afirmación se puede comprobar en código.
    """
    perfil_txt = _texto_del_perfil(perfil)
    validos = []
    for problema in problemas:
        citados = _ENTRE_COMILLAS.findall(problema)
        if citados and _DICE_QUE_NO_ESTA.search(problema) and all(_esta_en_el_perfil(c, perfil_txt) for c in citados):
            continue
        validos.append(problema)
    return validos


_PIDE_INCLUIR = re.compile(r"\b(?:include|add|mention|list|incluí|incluir|agregá|agregar|mencioná|mencionar|sumá)\b",
                           re.IGNORECASE)


def descartar_sugerencias_resueltas(sugerencias: list[str], contenido_cv: str) -> list[str]:
    """Una sugerencia de "incluir X" sobra si X ya está en el CV (el revisor no lo vio)."""
    cv_txt = _normalizar(contenido_cv)
    return [
        s for s in sugerencias
        if not (
            _PIDE_INCLUIR.search(s)
            and (citados := _ENTRE_COMILLAS.findall(s))
            and all(_normalizar(c) in cv_txt for c in citados)
        )
    ]


def validar_cv(generado: CVGenerado, perfil: Perfil, vacante: Vacante | None = None, idioma: Idioma = "es") -> list[str]:
    """Validador determinístico del CV generado (citas, experiencias completas y texto libre)."""
    problemas: list[str] = []
    ids_por_tipo = {
        "skill": {s.id for s in perfil.skills},
        "experiencia": {e.id for e in perfil.experiencias},
    }
    citados = {
        "skill": generado.skills_ids,
        "experiencia": [e.id for e in generado.experiencias],
    }
    for tipo, ids in citados.items():
        for item_id in ids:
            if item_id not in ids_por_tipo[tipo]:
                problemas.append(f"Cita la {tipo} '{item_id}', que no existe en el perfil")

    # Todas las experiencias van, aunque sea con un bullet: sacar un trabajo deja un hueco en
    # las fechas. Lo controla el código, no depende de que el modelo se acuerde.
    for exp in perfil.experiencias:
        if exp.id not in citados["experiencia"]:
            problemas.append(
                f"Falta la experiencia '{exp.id}' ({exp.rol} · {exp.empresa}): todas las experiencias "
                "van, las menos relevantes con un solo bullet"
            )

    texto_libre = "\n".join([generado.resumen] + [b for e in generado.experiencias for b in e.bullets])
    problemas += validar_texto(texto_libre, perfil, vacante, idioma)
    return problemas


def diff_de_edicion(anterior: str, nuevo: str, version_anterior: int) -> dict:
    """Qué cambió el usuario al editar el CV (el humano necesita ver diffs).

    Returns:
        `texto` (diff unificado para mostrar en pantalla), `agregadas` y `quitadas` (cantidad
        de líneas, lo único que va a la traza: el CV tiene datos personales).
    """
    lineas = list(difflib.unified_diff(
        anterior.splitlines(), nuevo.splitlines(),
        fromfile=f"versión {version_anterior}", tofile=f"versión {version_anterior + 1}", lineterm="", n=1,
    ))
    cambios = [l for l in lineas if not l.startswith(("+++", "---"))]
    return {
        "texto": "\n".join(lineas),
        "agregadas": sum(1 for l in cambios if l.startswith("+")),
        "quitadas": sum(1 for l in cambios if l.startswith("-")),
    }


# Secciones que el código arma desde el perfil: cada ítem tiene que existir en el perfil.
_SECCIONES_DEL_PERFIL = {
    _normalizar(t[clave]): clave
    for t in _TITULOS.values()
    for clave in ("skills", "educacion", "certificaciones", "idiomas")
}


def items_fuera_del_perfil(contenido: str, perfil: Perfil) -> list[str]:
    """Chequeo estructural, sin depender del idioma: cada ítem de Habilidades, Educación,
    Certificaciones e Idiomas tiene que estar en el perfil (esas secciones las arma el código).

    Detecta, por ejemplo, "Kubernetes" agregado a la lista de habilidades en un CV en inglés,
    donde la forma de la palabra no alcanza como señal.
    """
    perfil_txt = _texto_del_perfil(perfil)
    problemas, seccion = [], None
    for linea in contenido.splitlines():
        if linea.startswith("## "):
            seccion = _SECCIONES_DEL_PERFIL.get(_normalizar(linea[3:].strip()))
            continue
        if seccion is None or not linea.strip():
            continue
        texto = linea.strip().lstrip("-•* ").strip()
        if seccion == "skills":
            items = [i.strip() for i in re.split(r"[·,|]", texto) if i.strip()]
        else:
            # "- Título · Institución (2017 – 2022)" o "- English (Bilingual)": se mira la primera parte.
            items = [re.split(r" · | \(", texto)[0].strip()]
        for item in items:
            if item and not _esta_en_el_perfil(item, perfil_txt) and _normalizar(item) not in _PALABRAS_COMUNES:
                problemas.append(f"Agregaste \"{item}\" en una sección que sale de tu perfil, pero no está en tu perfil")
    return problemas


def validar_edicion(contenido: str, perfil: Perfil, vacante: Vacante | None = None) -> list[str]:
    """Advertencias sobre un CV editado por el usuario: avisan, no bloquean (es su CV)."""
    idioma = idioma_del_cv(vacante)[0] if vacante is not None else "es"
    estructurales = items_fuera_del_perfil(contenido, perfil)
    ya_marcados = {_normalizar(re.search(r'"(.+)"', p).group(1)) for p in estructurales}
    por_texto = [
        p for p in validar_texto(contenido, perfil, vacante, idioma)
        if not any(marca in _normalizar(p) for marca in ya_marcados)
    ]
    return estructurales + por_texto


# ---------------------------------------------------------------------------
# Armado del CV desde el perfil
# ---------------------------------------------------------------------------

_MESES_EN = {
    "ene": "Jan", "enero": "January", "feb": "Feb", "febrero": "February", "mar": "Mar",
    "marzo": "March", "abr": "Apr", "abril": "April", "may": "May", "mayo": "May", "jun": "Jun",
    "junio": "June", "jul": "Jul", "julio": "July", "ago": "Aug", "agosto": "August", "sep": "Sep",
    "sept": "Sep", "set": "Sep", "septiembre": "September", "setiembre": "September", "oct": "Oct",
    "octubre": "October", "nov": "Nov", "noviembre": "November", "dic": "Dec", "diciembre": "December",
}
_ACTUAL = {"actual", "actualidad", "presente", "hoy", "a la fecha", "en curso"}


def _traducir_fecha(fecha: str, idioma: Idioma) -> str:
    """Traduce meses y "actualidad" con una tabla fija (traducir no es inventar)."""
    if idioma != "en":
        return fecha
    if _normalizar(fecha.strip()) in _ACTUAL:
        return "Present"
    return re.sub(r"[A-Za-zÁÉÍÓÚáéíóú]+", lambda m: _MESES_EN.get(_normalizar(m.group()), m.group()), fecha)


def _periodo(inicio: str | None, fin: str | None, idioma: Idioma, *, abierto: bool) -> str:
    """Período "inicio – fin". En una experiencia sin fin, el fin es "actual"/"Present"."""
    t = _TITULOS["en" if idioma == "en" else "es"]
    fin_txt = _traducir_fecha(fin, idioma) if fin else (t["actual"] if abierto and inicio else "")
    inicio_txt = _traducir_fecha(inicio, idioma) if inicio else ""
    return " – ".join(p for p in (inicio_txt, fin_txt) if p)


def renderizar(generado: CVGenerado, perfil: Perfil, idioma: Idioma) -> CVAdaptado:
    """Arma el CV en Markdown tomando los datos fácticos del perfil.

    Empresas, cargos, fechas, nombres de habilidades, títulos, certificaciones e idiomas
    salen del perfil; del modelo solo salen el resumen, el orden y los bullets. Los datos de
    contacto los agrega el código en el encabezado: nunca pasaron por el modelo.
    """
    t = _TITULOS["en" if idioma == "en" else "es"]
    skills = {s.id: s for s in perfil.skills}
    experiencias = {e.id: e for e in perfil.experiencias}
    educacion = {e.id: e for e in perfil.educacion}
    certificaciones = {c.id: c for c in perfil.certificaciones}
    idiomas = {i.id: i for i in perfil.idiomas}

    partes = []
    if perfil.nombre:
        partes.append(f"# {perfil.nombre}")
    if perfil.contacto:
        c = perfil.contacto
        datos = [d for d in (c.email, c.telefono, c.ciudad, c.linkedin) if d]
        if datos:
            partes.append(" · ".join(datos))
    partes.append(f"## {t['resumen']}\n{generado.resumen.strip()}")

    nombres_skills = [skills[i].nombre for i in generado.skills_ids if i in skills]
    if nombres_skills:
        partes.append(f"## {t['skills']}\n" + " · ".join(nombres_skills))

    bloques_exp = []
    for adaptada in generado.experiencias:
        exp = experiencias.get(adaptada.id)
        if exp is None:
            continue
        periodo = _periodo(exp.inicio, exp.fin, idioma, abierto=True)
        rol = adaptada.rol_traducido if (adaptada.rol_traducido and idioma == "en") else exp.rol
        encabezado = f"### {rol} · {exp.empresa}" + (f" ({periodo})" if periodo else "")
        bloques_exp.append(encabezado + "\n" + "\n".join(f"- {b.strip()}" for b in adaptada.bullets))
    if bloques_exp:
        partes.append(f"## {t['experiencia']}\n" + "\n\n".join(bloques_exp))

    # Educación, certificaciones e idiomas: completos y siempre iguales, desde el perfil.
    edu = list(educacion.values())
    if edu:
        partes.append(f"## {t['educacion']}\n" + "\n".join(
            f"- {e.titulo} · {e.institucion}"
            + (f" ({p})" if (p := _periodo(e.inicio, e.fin, idioma, abierto=False)) else "")
            for e in edu
        ))

    certs = list(certificaciones.values())
    if certs:
        partes.append(f"## {t['certificaciones']}\n" + "\n".join(
            f"- {c.nombre}" + (f" · {c.emisor}" if c.emisor else "") + (f" ({c.anio})" if c.anio else "")
            for c in certs
        ))

    langs = list(idiomas.values())
    if langs:
        partes.append(f"## {t['idiomas']}\n" + "\n".join(
            f"- {_traducir_idioma(i.idioma, idioma)}"
            + (f" ({_traducir_idioma(i.nivel, idioma)})" if i.nivel else "")
            for i in langs
        ))

    usados = (
        generado.skills_ids
        + [e.id for e in generado.experiencias]
        + list(educacion) + list(certificaciones) + list(idiomas)
    )
    return CVAdaptado(
        vacante_id="",
        contenido="\n\n".join(partes),
        idioma=idioma,
        items_usados=[i for i in usados if i in set(perfil.item_ids())],
    )


# ---------------------------------------------------------------------------
# Generación y revisión con el modelo
# ---------------------------------------------------------------------------

def _prompt_generacion(perfil: Perfil, vacante: Vacante, idioma: str, redactar: str, reglas: str, problemas: list[str]) -> str:
    builder = ContextBuilder(total_budget_tokens=10000, reserve_output_tokens=2000)
    builder.add("Instrucciones", redactar, priority=10, required=True)
    builder.add("Reglas", reglas, priority=10, required=True)
    builder.add("Perfil del candidato (con ids)", json.dumps(perfil.para_prompt(), ensure_ascii=False),
                priority=9, required=True, max_tokens=3000)
    builder.add("Vacante", delimitar("vacante", f"{vacante.titulo} · {vacante.empresa}\n\n{vacante.descripcion}"),
                priority=8, required=True, max_tokens=2000)
    builder.add("Idioma", f"Escribí todo en: {'inglés' if idioma == 'en' else 'español'}.", priority=10, required=True)
    if problemas:
        builder.add("Corregí estos problemas de la versión anterior", "\n".join(f"- {p}" for p in problemas),
                    priority=10, required=True)
    builder.add("Formato de salida", f"Devolvé SOLO un JSON que cumpla este schema:\n{schema_para_prompt(CVGenerado)}",
                priority=10, required=True)
    return builder.build()["text"]


def _prompt_revision(perfil: Perfil, vacante: Vacante, cv: CVAdaptado, idioma: str, checklist: str) -> str:
    builder = ContextBuilder(total_budget_tokens=10000, reserve_output_tokens=1000)
    builder.add("Checklist", checklist, priority=10, required=True)
    builder.add("Perfil original", json.dumps(perfil.para_prompt(), ensure_ascii=False),
                priority=9, required=True, max_tokens=3000)
    builder.add("Vacante", delimitar("vacante", f"{vacante.titulo}\n\n{vacante.descripcion}"),
                priority=7, required=True, max_tokens=1500)
    builder.add("Idioma esperado", "inglés" if idioma == "en" else "español", priority=10, required=True)
    builder.add("CV adaptado a revisar", delimitar("cv", cv.contenido), priority=10, required=True)
    builder.add("Formato de salida", f"Devolvé SOLO un JSON que cumpla este schema:\n{schema_para_prompt(RevisionCV)}",
                priority=10, required=True)
    return builder.build()["text"]


SYSTEM_GENERADOR = (
    "Adaptás CVs usando exclusivamente la información del perfil del candidato. Respondés solo "
    "con JSON válido. " + REGLA_DATOS_NO_INSTRUCCIONES
)
SYSTEM_REVISOR = (
    "Revisás CVs adaptados contra el perfil original con un checklist. Respondés solo con JSON "
    "válido. " + REGLA_DATOS_NO_INSTRUCCIONES
)


async def adaptar_cv(
    provider: LLMProvider,
    skills: SkillLoader,
    perfil: Perfil,
    vacante: Vacante,
    *,
    max_vueltas: int = 2,
    timeout_seconds: float = 30.0,
    max_retries: int = 2,
    retry_base_delay_seconds: float = 0.25,
) -> ResultadoAdaptacion:
    """Genera el CV adaptado: generador → validador → revisor, con hasta `max_vueltas` correcciones.

    Args:
        provider: LLM (Gemini o fake).
        skills: Loader de skills.
        perfil: Perfil confirmado del candidato.
        vacante: Vacante objetivo; su idioma define el del CV.
        max_vueltas: Regeneraciones permitidas después de la primera versión.

    Returns:
        `ResultadoAdaptacion` con el CV y los problemas que hayan quedado sin resolver.
    """
    idioma, aviso_idioma = idioma_del_cv(vacante)
    # La skill `adaptacion-cv` guía al agente; acá solo se leen sus recursos como datos.
    redactar = skills.load_resource(SKILL, "references/redactar-cv.md")
    reglas = skills.load_resource(SKILL, "references/reglas-cv.md")
    checklist = skills.load_resource(SKILL, "references/checklist-revision.md")

    problemas: list[str] = []
    sugerencias: list[str] = []
    historial: list[dict] = []
    tokens_in = tokens_out = 0
    cv: CVAdaptado | None = None

    for vuelta in range(max_vueltas + 1):
        generado = await generate_structured(
            provider,
            _prompt_generacion(perfil, vacante, idioma, redactar, reglas, problemas),
            CVGenerado,
            system=SYSTEM_GENERADOR,
            temperature=0.3,
            timeout_seconds=timeout_seconds,
            max_retries=max_retries,
            base_delay_seconds=retry_base_delay_seconds,
        )
        tokens_in += generado.input_tokens
        tokens_out += generado.output_tokens
        cv = renderizar(generado.value, perfil, idioma).model_copy(update={"vacante_id": vacante.id})

        problemas = validar_cv(generado.value, perfil, vacante, idioma)
        origen = "validador"
        if not problemas:
            revision = await generate_structured(
                provider,
                _prompt_revision(perfil, vacante, cv, idioma, checklist),
                RevisionCV,
                system=SYSTEM_REVISOR,
                timeout_seconds=timeout_seconds,
                max_retries=max_retries,
                base_delay_seconds=retry_base_delay_seconds,
            )
            tokens_in += revision.input_tokens
            tokens_out += revision.output_tokens
            # Bloquea lo que el revisor etiquetó como criterio 1, 2 o 4 (aunque haya puesto
            # "aprobado"), salvo las quejas que el código comprueba que son falsas.
            problemas = descartar_quejas_falsas(revision.value.problemas, perfil)
            sugerencias = descartar_sugerencias_resueltas(revision.value.sugerencias, cv.contenido)
            origen = "revisor"

        historial.append({"vuelta": vuelta, "origen": origen, "problemas": problemas})
        if not problemas:
            break

    return ResultadoAdaptacion(
        cv=cv,
        problemas_pendientes=problemas,
        vueltas=len(historial),
        input_tokens=tokens_in,
        output_tokens=tokens_out,
        avisos=[aviso_idioma] if aviso_idioma else [],
        sugerencias=sugerencias,
        historial=historial,
    )
