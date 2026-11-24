"""Minimización de datos personales del CV antes de mandarlo al modelo (C4 p5, C10 p20).

El CV trae datos que el modelo no necesita para entender el perfil: DNI, CUIL, teléfono,
email, dirección, fecha de nacimiento, URL de LinkedIn. Se reemplazan por marcadores
(`[DNI]`, `[EMAIL]`…) **antes** de la llamada a Gemini. Los de contacto (email, teléfono,
LinkedIn) se conservan localmente para que el usuario los confirme y el código los agregue
al encabezado del CV; nunca pasan por el modelo ni se escriben en las trazas (solo la
cantidad de cada tipo).

Es una heurística con expresiones regulares: cubre los formatos habituales en CVs de
Argentina y la región. Lo que no tiene formato reconocible (una dirección sin la etiqueta
"Dirección:", por ejemplo) puede pasar: es una limitación documentada, y el usuario ve el
perfil extraído antes de confirmarlo.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import re

_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_LINKEDIN = re.compile(r"(?:https?://)?(?:[a-z]{2,3}\.)?linkedin\.com/[^\s,;)]+", re.IGNORECASE)
_CUIL = re.compile(r"\b(?:20|23|24|27|30|33|34)-?\d{8}-?\d\b")
_DNI_CON_ETIQUETA = re.compile(
    r"\b(?:DNI|D\.N\.I\.?|documento)\s*(?:n[°º.]?\s*)?:?\s*\d{1,2}\.?\d{3}\.?\d{3}\b", re.IGNORECASE
)
_DNI_CON_PUNTOS = re.compile(r"(?<![\d.])\d{2}\.\d{3}\.\d{3}(?![\d.])")
_FECHA_NACIMIENTO = re.compile(
    r"(?P<etiqueta>\b(?:fecha\s+de\s+nacimiento|nacimiento|nacid[oa]\s+el|f\.\s*nac\.?)\s*:?\s*)"
    r"\d{1,2}[/.-]\d{1,2}[/.-]\d{2,4}",
    re.IGNORECASE,
)
_DIRECCION = re.compile(r"(?P<etiqueta>^[ \t]*(?:direcci[oó]n|domicilio|address)[ \t]*:[ \t]*).+$",
                        re.IGNORECASE | re.MULTILINE)
_TELEFONO = re.compile(r"(?:\+\d[\d\s().-]{7,}\d)|(?<!\d)(?:\(?\d{2,4}\)?[\s.-]?)?\d{4}[\s.-]?\d{4}(?!\d)")
_ETIQUETA_TELEFONO = re.compile(r"(?:tel|tel[eé]fono|cel|celular|m[oó]vil|whatsapp|phone)\W{0,3}$", re.IGNORECASE)


# Cómo se nombra cada tipo de dato para el usuario (chat y traza).
NOMBRES = {"email": "email", "telefono": "teléfono", "dni": "DNI", "cuil": "CUIL", "direccion": "dirección",
           "fecha_nacimiento": "fecha de nacimiento", "linkedin": "LinkedIn"}


@dataclass
class TextoEnmascarado:
    """Texto listo para el modelo + lo que se encontró (para contacto y para la traza)."""

    texto: str
    encontrados: dict[str, list[str]] = field(default_factory=dict)

    def conteo(self) -> dict[str, int]:
        """Cantidad por tipo: es lo único que se puede registrar en una traza."""
        return {tipo: len(valores) for tipo, valores in self.encontrados.items() if valores}

    def primero(self, tipo: str) -> str | None:
        valores = self.encontrados.get(tipo) or []
        return valores[0] if valores else None


def _es_telefono(match: re.Match, texto: str) -> bool:
    """Evita confundir un rango de años ("2020-2022") con un teléfono."""
    valor = match.group()
    digitos = sum(c.isdigit() for c in valor)
    if valor.startswith("+") or digitos >= 10:
        return True
    return bool(_ETIQUETA_TELEFONO.search(texto[max(0, match.start() - 15): match.start()]))


def enmascarar(texto: str) -> TextoEnmascarado:
    """Reemplaza los datos personales del texto por marcadores.

    Args:
        texto: Texto del CV.

    Returns:
        `TextoEnmascarado` con el texto seguro y los valores encontrados por tipo.
    """
    encontrados: dict[str, list[str]] = {}

    def reemplazar(patron: re.Pattern, tipo: str, texto: str, *, conserva_etiqueta: bool = False, filtro=None) -> str:
        def _sub(match: re.Match) -> str:
            if filtro and not filtro(match, texto):
                return match.group()
            etiqueta = match.group("etiqueta") if conserva_etiqueta else ""
            encontrados.setdefault(tipo, []).append(match.group()[len(etiqueta):].strip())
            return f"{etiqueta}[{tipo.upper()}]"
        return patron.sub(_sub, texto)

    # El orden importa: primero lo más específico (un email o un CUIL contienen dígitos).
    texto = reemplazar(_EMAIL, "email", texto)
    texto = reemplazar(_LINKEDIN, "linkedin", texto)
    texto = reemplazar(_DIRECCION, "direccion", texto, conserva_etiqueta=True)
    texto = reemplazar(_FECHA_NACIMIENTO, "fecha_nacimiento", texto, conserva_etiqueta=True)
    texto = reemplazar(_CUIL, "cuil", texto)
    texto = reemplazar(_DNI_CON_ETIQUETA, "dni", texto)
    texto = reemplazar(_DNI_CON_PUNTOS, "dni", texto)
    texto = reemplazar(_TELEFONO, "telefono", texto, filtro=_es_telefono)
    return TextoEnmascarado(texto=texto, encontrados=encontrados)
