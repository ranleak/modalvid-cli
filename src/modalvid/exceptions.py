from __future__ import annotations

from typing import Any


class ModalVidError(Exception):
    """Base exception for all modalvid errors."""


class ConfigurationError(ModalVidError):
    """Raised when configuration or base URL validation fails."""


class ConnectionAPIError(ModalVidError):
    """Raised when the API cannot be reached or times out."""


class APIError(ModalVidError):
    """Raised when the API returns a non-success HTTP status code."""

    def __init__(
        self,
        status_code: int,
        detail: str,
        *,
        payload: Any = None,
    ) -> None:
        self.status_code = status_code
        self.detail = detail
        self.payload = payload
        super().__init__(f"HTTP {status_code}: {detail}")


class ValidationAPIError(APIError):
    """Raised on HTTP 422 FastAPI validation errors."""

    def __init__(self, errors: list[dict[str, Any]], *, payload: Any = None) -> None:
        self.errors = errors
        lines: list[str] = []
        for item in errors:
            loc = ".".join(str(part) for part in item.get("loc", []))
            msg = item.get("msg", "Invalid value")
            lines.append(f"{loc}: {msg}" if loc else msg)
        summary = "; ".join(lines) if lines else "Request validation failed"
        super().__init__(422, summary, payload=payload)