"""Typed error hierarchy, strict JSON parser, and canonical CLI exit codes."""

from __future__ import annotations

import json
from typing import Any, Final

EXIT_OK: Final[int] = 0
EXIT_VALIDATION: Final[int] = 1
EXIT_PENDING_STRICT: Final[int] = 2
EXIT_RUNTIME: Final[int] = 3


class VizReviewError(Exception):
    """Base error for vizreview."""

    exit_code: int = EXIT_RUNTIME


class ValidationIssue:
    """Single structured schema or semantic validation failure."""

    __slots__ = ("code", "message", "path")

    def __init__(self, path: str, code: str, message: str) -> None:
        self.path = path
        self.code = code
        self.message = message

    def to_dict(self) -> dict[str, str]:
        return {"path": self.path, "code": self.code, "message": self.message}

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, ValidationIssue):
            return NotImplemented
        return (self.path, self.code, self.message) == (other.path, other.code, other.message)

    def __repr__(self) -> str:
        return f"ValidationIssue(path={self.path!r}, code={self.code!r}, message={self.message!r})"


class SchemaValidationError(VizReviewError):
    """Raised when a payload or feedback document fails v1 validation."""

    exit_code: int = EXIT_VALIDATION

    def __init__(self, issues: list[ValidationIssue]) -> None:
        self.issues = issues
        summary = "; ".join(f"{i.path}: [{i.code}] {i.message}" for i in issues)
        super().__init__(summary)

    def to_list(self) -> list[dict[str, str]]:
        return [issue.to_dict() for issue in self.issues]


class StorageError(VizReviewError):
    """Raised on file-system IO, JSON parse, or runtime metadata failures."""

    exit_code: int = EXIT_RUNTIME


class PayloadInputError(VizReviewError):
    """Raised when input payload file is missing, unreadable, or malformed JSON."""

    exit_code: int = EXIT_VALIDATION


class WorkerStartupError(VizReviewError):
    """Raised when the detached HTTP worker fails to start or become healthy."""

    exit_code: int = EXIT_RUNTIME


def _reject_json_constant(constant: str) -> Any:
    raise PayloadInputError(f"Non-standard JSON constant not allowed: {constant}")


def parse_strict_json(raw: str) -> Any:
    """Parse JSON strictly, rejecting NaN, Infinity, and -Infinity."""
    try:
        return json.loads(raw, parse_constant=_reject_json_constant)
    except PayloadInputError:
        raise
    except json.JSONDecodeError as exc:
        raise PayloadInputError(f"Invalid JSON: {exc}") from exc
