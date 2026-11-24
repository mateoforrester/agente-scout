"""Formato de números y horas para la interfaz: `2.1k tokens`, `980 ms`, `USD 0,006`, hora local.

Funciones puras (sin Streamlit), para que todo el panel muestre los números igual.
"""

from __future__ import annotations

from datetime import datetime


def cantidad(n: int, singular: str, plural: str) -> str:
    return f"{n} {singular if n == 1 else plural}"


def numero(valor: int | float | None) -> str:
    """Miles con punto, sin decimales de más: 1100000.0 → 1.100.000."""
    if valor is None:
        return "?"
    if abs(valor - round(valor)) < 0.005:
        return f"{round(valor):,}".replace(",", ".")
    # Con decimales: 1,234.5 → 1.234,50 (formato argentino).
    return f"{valor:,.2f}".replace(",", "_").replace(".", ",").replace("_", ".")


def tokens(n: int | float | None) -> str:
    if not n:
        return "0"
    n = int(n)
    return f"{n / 1000:.1f}k".replace(".0k", "k") if n >= 1000 else str(n)


def ms(valor: int | float | None) -> str:
    if valor is None:
        return "–"
    return f"{valor / 1000:.1f} s" if valor >= 1000 else f"{int(valor)} ms"


def usd(valor: float | None) -> str:
    if valor is None:
        return "USD –"
    texto = f"{valor:.4f}".rstrip("0").rstrip(".") if valor >= 0.0001 else ("0" if valor == 0 else f"{valor:.6f}")
    return f"USD {texto.replace('.', ',')}"


def segundos(valor: float | None) -> str:
    if valor is None:
        return "–"
    if valor < 1:
        return "<1 s"
    return f"{valor:.0f} s" if valor >= 10 else f"{valor:.1f} s".replace(".", ",")


def hora(iso: str | None) -> str:
    """Hora local (HH:MM:SS) de un instante ISO en UTC; si no se puede leer, lo que venga."""
    if not iso:
        return ""
    try:
        return datetime.fromisoformat(iso).astimezone().strftime("%H:%M:%S")
    except ValueError:
        return iso[11:19]
