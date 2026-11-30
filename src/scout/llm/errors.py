"""Jerarquía de errores de la capa de modelos.

La regla que sostiene: reintentar únicamente lo que
podría cambiar al repetir. Configuración e input inválido no se reintentan;
límites de uso, timeouts y fallas temporales sí, con backoff.
"""


class LLMError(Exception):
    """Error base de la capa de modelos."""


class ProviderConfigurationError(LLMError):
    """Configuración o credenciales inválidas. No se reintenta."""


class InvalidRequestError(LLMError):
    """Input inválido (por ejemplo, prompt vacío). No se reintenta."""


class InvalidProviderResponseError(LLMError):
    """El proveedor respondió, pero no cumplió el contrato (vacío o con forma inválida)."""


class TransientProviderError(LLMError):
    """Falla temporal del proveedor. Puede reintentarse."""


class RateLimitError(TransientProviderError):
    """El proveedor rechazó temporalmente por límite de uso (429)."""


class ProviderTimeoutError(TransientProviderError):
    """La llamada excedió el tiempo máximo permitido."""


class CuotaAgotadaError(LLMError):
    """Se agotó la cuota diaria de la API key (429 con límite "por día"). No se reintenta.

    Distinto de `RateLimitError` (límite por minuto): reintentar en segundos no sirve, la cuota
    se renueva al día siguiente (en el plan gratuito, 500 consultas por día).
    """


def mensaje_para_el_usuario(exc: LLMError) -> str:
    """Qué decirle al usuario cuando el modelo falla. Un solo texto para el agente, la carga del CV y
    la vacante pegada: así la misma falla se explica igual en toda la app."""
    if isinstance(exc, CuotaAgotadaError):
        return ("Se agotó la cuota diaria de Gemini de tu API key (en el plan gratuito, 500 consultas por día). "
                "Se renueva sola al día siguiente; mientras tanto no puedo consultar al modelo.")
    if isinstance(exc, ProviderTimeoutError):
        return ("Gemini no respondió a tiempo (no es un problema tuyo ni de tu pedido). "
                "Probá de nuevo en un minuto.")
    if isinstance(exc, TransientProviderError):
        return ("Gemini está con mucha demanda en este momento (no es un problema tuyo ni de tu pedido). "
                "Probá de nuevo en un minuto.")
    return "No pude continuar por una falla del modelo. Probá de nuevo en un momento."
