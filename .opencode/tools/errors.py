#!/usr/bin/env python3
"""Structured failure categories and exception type for cross-platform execution."""
from __future__ import annotations

from typing import Any

# Explicit, deterministic failure categories.
ENVIRONMENT_NOT_READY = "ENVIRONMENT_NOT_READY"
PYTHON_NOT_FOUND = "PYTHON_NOT_FOUND"
DEPENDENCY_MISSING = "DEPENDENCY_MISSING"
INPUT_FILE_NOT_FOUND = "INPUT_FILE_NOT_FOUND"
INVALID_PDF = "INVALID_PDF"
INVALID_DWG_DXF = "INVALID_DWG_DXF"
CONVERTER_NOT_FOUND = "CONVERTER_NOT_FOUND"
CONVERSION_FAILED = "CONVERSION_FAILED"
PIPELINE_FAILED = "PIPELINE_FAILED"

ALL_ERROR_CODES = frozenset({
    ENVIRONMENT_NOT_READY,
    PYTHON_NOT_FOUND,
    DEPENDENCY_MISSING,
    INPUT_FILE_NOT_FOUND,
    INVALID_PDF,
    INVALID_DWG_DXF,
    CONVERTER_NOT_FOUND,
    CONVERSION_FAILED,
    PIPELINE_FAILED,
})

# All categories below represent deterministic failures that must NOT trigger
# agent retry loops or broad filesystem exploration.
NON_RETRYABLE_CODES = frozenset({
    ENVIRONMENT_NOT_READY,
    PYTHON_NOT_FOUND,
    DEPENDENCY_MISSING,
    INPUT_FILE_NOT_FOUND,
    INVALID_PDF,
    INVALID_DWG_DXF,
    CONVERTER_NOT_FOUND,
    CONVERSION_FAILED,
})

EXIT_CODES = {
    ENVIRONMENT_NOT_READY: 10,
    PYTHON_NOT_FOUND: 11,
    DEPENDENCY_MISSING: 12,
    INPUT_FILE_NOT_FOUND: 20,
    INVALID_PDF: 21,
    INVALID_DWG_DXF: 22,
    CONVERTER_NOT_FOUND: 30,
    CONVERSION_FAILED: 31,
    PIPELINE_FAILED: 1,
}


def exit_code_for(code: str | None) -> int:
    if not code:
        return 1
    return EXIT_CODES.get(code, 1)


def is_retryable(code: str | None) -> bool:
    if not code:
        return False
    return code not in NON_RETRYABLE_CODES and code != PIPELINE_FAILED


class PipelineError(RuntimeError):
    """Structured error carrying a failure category and actionable hint."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        hint: str | None = None,
        details: dict[str, Any] | None = None,
        retryable: bool = False,
    ) -> None:
        super().__init__(message)
        self.code = code if code in ALL_ERROR_CODES else PIPELINE_FAILED
        self.message = str(message)
        self.hint = hint
        self.details = dict(details or {})
        self.retryable = bool(retryable)

    def to_dict(
        self,
        *,
        timings: dict[str, Any] | None = None,
        counters: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return error_payload(
            self.code,
            self.message,
            hint=self.hint,
            details=self.details,
            retryable=self.retryable,
            timings=timings,
            counters=counters,
        )


def error_payload(
    code: str,
    message: str,
    *,
    hint: str | None = None,
    details: dict[str, Any] | None = None,
    retryable: bool = False,
    timings: dict[str, Any] | None = None,
    counters: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a consistent JSON-serializable failure payload."""
    normalized = code if code in ALL_ERROR_CODES else PIPELINE_FAILED
    payload: dict[str, Any] = {
        "ok": False,
        "status": normalized.lower(),
        "error_code": normalized,
        "message": str(message),
        "retryable": bool(retryable),
    }
    if hint:
        payload["hint"] = str(hint)
    if details:
        payload["details"] = dict(details)
    if timings is not None:
        payload["timings"] = dict(timings)
    if counters is not None:
        payload["counters"] = dict(counters)
    return payload
