"""Typed error hierarchy and canonical CLI exit codes for vizreview."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

EXIT_OK: Final[int] = 0
EXIT_VALIDATION: Final[int] = 1
EXIT_PENDING_STRICT: Final[int] = 2
EXIT_RUNTIME: Final[int] = 3


class VizReviewError(Exception):
    """Base error for vizreview."""

    exit_code: int = EXIT_RUNTIME


@dataclass(frozen=True, slots=True)
class ValidationIssue:
    """Single structured schema or semantic validation failure."""

    path: str
    code: str
    message: str

    def to_dict(self) -> dict[str, str]:
        return {"path": self.path, "code": self.code, "message": self.message}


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
