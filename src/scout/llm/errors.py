"""Jerarquía de errores de la capa de modelos.

Basada en `errors.py` de la Clase 3. La regla que sostiene: reintentar únicamente lo que
podría cambiar al repetir (C3 p17). Configuración e input inválido no se reintentan;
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
