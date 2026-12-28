#!/usr/bin/env python3
"""Lightweight structured timing and counter instrumentation.

Tracks stage durations and command/retry counts without logging secrets,
credentials, document text, or unnecessary personal data.
"""
from __future__ import annotations

import time
from contextlib import contextmanager
from typing import Iterator

STAGE_FIELDS = (
    "environment_bootstrap_s",
    "dependency_validation_s",
    "file_validation_s",
    "dwg_conversion_s",
    "drawing_inspection_s",
    "document_extraction_s",
    "ai_processing_s",
    "total_pipeline_s",
)


class RunMetrics:
    """Accumulates wall-clock durations (seconds) and execution counters."""

    def __init__(self) -> None:
        self.timings: dict[str, float] = {field: 0.0 for field in STAGE_FIELDS}
        self.retry_count: int = 0
        self.failed_command_count: int = 0
        self.command_count: int = 0

    def add_duration(self, stage: str, seconds: float) -> None:
        value = max(0.0, float(seconds))
        current = self.timings.get(stage, 0.0)
        self.timings[stage] = round(current + value, 6)

    @contextmanager
    def measure(self, stage: str) -> Iterator[None]:
        start = time.perf_counter()
        try:
            yield
        finally:
            self.add_duration(stage, time.perf_counter() - start)

    def record_command(self, returncode: int | None) -> None:
        self.command_count += 1
        if returncode is None or returncode != 0:
            self.failed_command_count += 1

    def record_retry(self, count: int = 1) -> None:
        self.retry_count += max(0, int(count))

    def merge(self, timings: dict[str, float] | None = None, counters: dict[str, int] | None = None) -> None:
        if timings:
            for key, value in timings.items():
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    self.add_duration(key, float(value))
        if counters:
            self.retry_count += int(counters.get("retry_count") or 0)
            self.failed_command_count += int(counters.get("failed_command_count") or 0)
            self.command_count += int(counters.get("command_count") or 0)

    def timings_dict(self) -> dict[str, float]:
        return {k: round(float(v), 6) for k, v in self.timings.items()}

    def counters_dict(self) -> dict[str, int]:
        return {
            "retry_count": self.retry_count,
            "failed_command_count": self.failed_command_count,
            "command_count": self.command_count,
        }

    def to_dict(self) -> dict[str, dict[str, float | int]]:
        return {
            "timings": self.timings_dict(),
            "counters": self.counters_dict(),
        }
