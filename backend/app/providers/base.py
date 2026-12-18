"""External provider abstractions and errors."""
from __future__ import annotations


class ProviderError(Exception):
    """Raised when a configured external provider call fails."""

    def __init__(
        self,
        provider: str,
        message: str,
        status_code: int | None = None,
        retryable: bool = False,
    ) -> None:
        super().__init__(message)
        self.provider = provider
        self.message = message
        self.status_code = status_code
        self.retryable = retryable


class ProviderUnavailableError(ProviderError):
    """Raised when a provider has no configured API key."""

    def __init__(self, provider: str, message: str = "API key not configured") -> None:
        super().__init__(provider, message, status_code=None, retryable=False)
