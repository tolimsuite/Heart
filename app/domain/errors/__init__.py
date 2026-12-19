from __future__ import annotations

from typing import Any


class GatewayError(Exception):
    def __init__(
        self,
        message: str,
        *,
        code: str = "gateway_error",
        status_code: int = 400,
        details: dict | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.status_code = status_code
        self.details = details or {}

    def to_dict(self) -> dict:
        return {
            "error": {
                "code": self.code,
                "message": self.message,
                "details": self.details,
            }
        }


class NotFoundError(GatewayError):
    def __init__(self, message: str, *, details: dict | None = None) -> None:
        super().__init__(
            message, code="not_found", status_code=404, details=details
        )


class ValidationError(GatewayError):
    def __init__(self, message: str, *, details: dict | None = None) -> None:
        super().__init__(
            message, code="validation_error", status_code=422, details=details
        )


class ConflictError(GatewayError):
    def __init__(self, message: str, *, details: dict | None = None) -> None:
        super().__init__(
            message, code="conflict", status_code=409, details=details
        )


class ProviderFailure(Exception):
    """Normalized provider failure for sync/async task engines."""

    def __init__(
        self,
        message: str,
        *,
        provider: str,
        code: str = "provider_error",
        status_code: int = 502,
        failure_mode: str = "provider_unavailable",
        retry_action: str = "retry_with_backoff",
        retryable: bool = True,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.provider = provider
        self.code = code
        self.status_code = status_code
        self.failure_mode = failure_mode
        self.retry_action = retry_action
        self.retryable = retryable
        self.details = details or {}

    def to_dict(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "code": self.code,
            "message": self.message,
            "failure_modes": [self.failure_mode],
            "retry_action": self.retry_action,
            "retryable": self.retryable,
            "details": self.details,
        }


class ProviderConfigError(ProviderFailure):
    def __init__(
        self,
        message: str = "provider credentials are not configured",
        *,
        provider: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(
            message,
            provider=provider,
            code="provider_config_error",
            status_code=503,
            failure_mode="provider_config_error",
            retry_action="manual_configuration",
            retryable=False,
            details=details,
        )
