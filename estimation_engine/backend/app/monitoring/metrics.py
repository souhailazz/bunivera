
from __future__ import annotations

import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

try:
    from prometheus_client import Counter, Histogram, generate_latest
except ModuleNotFoundError:  # pragma: no cover - local dev fallback before deps install
    Counter = Histogram = None  # type: ignore[assignment]
    generate_latest = None  # type: ignore[assignment]

PIPELINE_EVENTS = Counter(
    "bunivera_pipeline_events_total",
    "Pipeline events emitted by Bunivera",
    ["phase", "status"],
) if Counter else None
PIPELINE_DURATION = Histogram(
    "bunivera_pipeline_phase_duration_seconds",
    "Duration of each Bunivera pipeline phase",
    ["phase"],
) if Histogram else None
TOKEN_USAGE = Counter(
    "bunivera_gemini_tokens_estimated_total",
    "Estimated Gemini token usage for structured synthesis",
    ["phase"],
) if Counter else None
CONFIDENCE = Histogram(
    "bunivera_pipeline_confidence",
    "Document confidence scores",
    buckets=(0.0, 0.25, 0.5, 0.72, 0.85, 0.95, 1.0),
) if Histogram else None


def record_pipeline_metrics(event: str, file_path: str | Path, *, status: str = "ok") -> None:
    if PIPELINE_EVENTS:
        PIPELINE_EVENTS.labels(phase=event, status=status).inc()
    print(f"[METRIC] {event} {status} for {file_path}", flush=True)


@contextmanager
def record_phase_duration(phase: str) -> Iterator[None]:
    start = time.perf_counter()
    try:
        yield
        if PIPELINE_EVENTS:
            PIPELINE_EVENTS.labels(phase=phase, status="ok").inc()
    except Exception:
        if PIPELINE_EVENTS:
            PIPELINE_EVENTS.labels(phase=phase, status="error").inc()
        raise
    finally:
        if PIPELINE_DURATION:
            PIPELINE_DURATION.labels(phase=phase).observe(time.perf_counter() - start)


def record_confidence(value: float | None) -> None:
    if value is not None and CONFIDENCE:
        CONFIDENCE.observe(float(value))


def record_token_usage(phase: str, text: str) -> None:
    # Cheap approximation: good enough for Grafana trend lines without a tokenizer.
    if TOKEN_USAGE:
        TOKEN_USAGE.labels(phase=phase).inc(max(1, len(text) // 4))


def render_prometheus() -> bytes:
    if generate_latest:
        return generate_latest()
    return b"# prometheus_client is not installed in this environment\n"
