from __future__ import annotations

"""Compatibility facade for provider contracts.

The frozen provider contracts live in the domain layer; this module keeps
adapter imports stable without re-defining models or interfaces.
"""

from app.domain.errors import ProviderConfigError, ProviderFailure
from app.domain.models.provider import ProviderRequest, ProviderResponse
from app.domain.ports.providers import ProviderAdapter

__all__ = [
    "ProviderAdapter",
    "ProviderConfigError",
    "ProviderFailure",
    "ProviderRequest",
    "ProviderResponse",
]
