"""Reglas de negocio en código sobre la evaluación de fit (PARCIAL_2.md, sección 6).

El modelo propone una evaluación (`EvaluacionFit`); la aplicación decide (`ResultadoFit`)
con reglas determinísticas y testeables (C2 p17, C7 p9-13):

- **Suficiencia** (inspirada en ANSWER / CLARIFY / ABSTAIN de C7): `NO_EVALUABLE` si la
  vacante no tiene contenido suficiente (se decide antes de gastar LLM); `FALTA_INFO` si
  falta un dato decisivo para las preferencias del usuario; `ERROR` si falló la técnica.
- **Restricciones duras**: modalidad, país, sueldo mínimo y sectores a evitar. Un dato
  faltante nunca cuenta como restricción violada.
- **Recomendación**: una etiqueta para la interfaz. Qué hacer con cada vacante
  (profundizar, proponer adaptar el CV) lo decide el agente, no estas reglas.
"""

from __future__ import annotations

from .schemas import (
    WORLDWIDE,
    DatoFaltante,
    EvaluacionFit,
    Preferencias,
    Recomendacion,
    ResultadoFit,
    Vacante,
    slugify,
)

# Por debajo de este largo, la descripción no permite evaluar con fundamento.
MIN_CHARS_DESCRIPCION = 80

# Umbrales de la etiqueta de recomendación (política versionada, C4 p15).
UMBRAL_AVANZAR = 70
UMBRAL_REVISAR = 50
CONFIANZA_MINIMA = 0.6

_ETIQUETA_MODALIDAD = {"remoto": "remota", "hibrido": "híbrida", "presencial": "presencial"}


def es_evaluable(vacante: Vacante) -> bool:
    """Una vacante sin descripción suficiente no se manda al LLM (ahorra costo)."""
    return len(vacante.descripcion.strip()) >= MIN_CHARS_DESCRIPCION


def datos_faltantes(vacante: Vacante, prefs: Preferencias | None) -> list[DatoFaltante]:
    """Datos que faltan en la vacante y que importan para las preferencias del usuario.

    Solo cuenta como faltante lo que el usuario efectivamente pidió: si no le importa la
    modalidad, que la vacante no la informe no es un problema.
    """
    if prefs is None:
        return []
    faltan: list[DatoFaltante] = []
    if prefs.modalidad and vacante.modalidad is None:
        faltan.append("modalidad")
    if prefs.pais_residencia and vacante.paises_elegibles is None:
        faltan.append("paises")
    if prefs.sueldo_minimo is not None and vacante.sueldo_min is None and vacante.sueldo_max is None:
        faltan.append("sueldo")
    return faltan


def _menciona_sector(sector: str, *textos: str | None) -> bool:
    """Coincidencia por palabras completas, sin tildes ni mayúsculas."""
    palabras_sector = set(slugify(sector).split("_"))
    for texto in textos:
        if texto and palabras_sector <= set(slugify(texto).split("_")):
            return True
    return False


def restricciones_violadas(
    vacante: Vacante,
    prefs: Preferencias | None,
    *,
    sector: str | None = None,
) -> tuple[list[str], list[str]]:
    """Chequea las restricciones duras del usuario.

    Args:
        vacante: Vacante normalizada.
        prefs: Preferencias vigentes.
        sector: Sector de la empresa según el LLM (las APIs no lo informan). El modelo
            informa el dato; la regla la aplica el código.

    Returns:
        Tupla `(violadas, advertencias)`. Las advertencias no descalifican.
    """
    if prefs is None:
        return [], []
    violadas: list[str] = []
    advertencias: list[str] = []

    if vacante.cerrada:
        violadas.append("La vacante ya no está publicada")

    if prefs.modalidad and vacante.modalidad is not None and vacante.modalidad not in prefs.modalidad:
        buscadas = " o ".join(_ETIQUETA_MODALIDAD[m] for m in prefs.modalidad)
        violadas.append(f"Modalidad {_ETIQUETA_MODALIDAD[vacante.modalidad]} (buscás {buscadas})")

    pais = prefs.pais_residencia
    if (
        pais
        and vacante.paises_elegibles is not None
        and WORLDWIDE not in vacante.paises_elegibles
        and pais not in vacante.paises_elegibles
    ):
        violadas.append(f"No es elegible desde {pais}")

    if prefs.sueldo_minimo is not None and (vacante.sueldo_max or vacante.sueldo_min):
        tope = vacante.sueldo_max or vacante.sueldo_min
        if vacante.moneda and vacante.moneda != prefs.moneda:
            advertencias.append(
                f"Sueldo publicado en {vacante.moneda}: no se compara con tu mínimo en {prefs.moneda}"
            )
        elif tope < prefs.sueldo_minimo:
            violadas.append(
                f"Sueldo máximo {tope:,.0f} {vacante.moneda or ''} por debajo de tu mínimo "
                f"{prefs.sueldo_minimo:,.0f} {prefs.moneda}".replace(",", ".")
            )

    for evitar in prefs.sectores_evitar:
        if _menciona_sector(evitar, sector, vacante.empresa, vacante.titulo, vacante.descripcion):
            violadas.append(f"Sector a evitar: {evitar}")

    if prefs.seniority_buscado and vacante.seniority and vacante.seniority not in prefs.seniority_buscado:
        advertencias.append(f"Seniority {vacante.seniority} distinto del que buscás")

    return violadas, advertencias


# Aviso cuando la vacante encaja pero no publica el sueldo (ver `recomendacion`).
AVISO_SUELDO_NO_PUBLICADO = "Sueldo no publicado: confirmalo en la entrevista"


def solo_falta_sueldo(faltan: list[str]) -> bool:
    """El único dato que falta es el sueldo (modalidad y países sí están)."""
    return list(faltan) == ["sueldo"]


def recomendacion(evaluacion: EvaluacionFit, *, violadas: list[str], faltan: list[str], sospechosa: bool) -> Recomendacion:
    """Etiqueta de recomendación con reglas de negocio post-modelo (C2 p17).

    El sueldo es el único dato faltante que **no bloquea** "avanzar": casi ninguna vacante real
    lo publica (9 de 10 en la prueba del 21/11) y se habla en la entrevista. Modalidad o países
    faltantes sí bloquean: deciden si la persona puede postularse. El status sigue siendo
    `FALTA_INFO` (la suficiencia se informa aparte de la recomendación, C7 p9-11).
    """
    if violadas:
        return "descartar"
    faltan_bloqueantes = [] if solo_falta_sueldo(faltan) else faltan
    if faltan_bloqueantes or sospechosa or evaluacion.confianza < CONFIANZA_MINIMA:
        return "revisar"
    if evaluacion.fit >= UMBRAL_AVANZAR:
        return "avanzar"
    if evaluacion.fit >= UMBRAL_REVISAR:
        return "revisar"
    return "descartar"


def decidir(
    vacante: Vacante,
    prefs: Preferencias | None,
    evaluacion: EvaluacionFit,
    *,
    sospecha_inyeccion: bool = False,
    version_skill: str | None = None,
    version_prompt: str | None = None,
) -> ResultadoFit:
    """Convierte la evaluación del modelo en la decisión de la aplicación."""
    faltan = datos_faltantes(vacante, prefs)
    violadas, advertencias = restricciones_violadas(vacante, prefs, sector=evaluacion.sector)
    if sospecha_inyeccion:
        advertencias.append("La vacante contiene texto que parece una instrucción al asistente: se ignoró")
    etiqueta = recomendacion(evaluacion, violadas=violadas, faltan=faltan, sospechosa=sospecha_inyeccion)
    if etiqueta == "avanzar" and solo_falta_sueldo(faltan):
        advertencias.append(AVISO_SUELDO_NO_PUBLICADO)
    return ResultadoFit(
        vacante_id=vacante.id,
        status="FALTA_INFO" if faltan else "EVALUADA",
        evaluacion=evaluacion,
        restricciones_violadas=violadas,
        falta_info=faltan,
        advertencias=advertencias,
        recomendacion=etiqueta,
        version_skill=version_skill,
        version_prompt=version_prompt,
    )


def no_evaluable(vacante: Vacante) -> ResultadoFit:
    """Resultado para una vacante sin contenido suficiente (no se llama al LLM)."""
    return ResultadoFit(
        vacante_id=vacante.id,
        status="NO_EVALUABLE",
        falta_info=["descripcion"],
        recomendacion="descartar",
    )


def error(vacante: Vacante, mensaje: str) -> ResultadoFit:
    """Resultado ante una falla técnica: es un error, nunca un "fit bajo" (C7 p11)."""
    return ResultadoFit(vacante_id=vacante.id, status="ERROR", error=mensaje, recomendacion="revisar")
