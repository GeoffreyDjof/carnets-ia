"""Traces OpenTelemetry : un span par étape et par outil, plus ceux de PydanticAI par appel de modèle.

Les spans sont écrits dans traces.jsonl à côté du journal. Si OTEL_EXPORTER_OTLP_ENDPOINT est
défini et que l'extra `otlp` est installé, ils partent aussi vers ce collecteur (Jaeger, Langfuse,
Phoenix, Logfire...). Le contenu des prompts n'est inclus que si VEILLE_TRACE_CONTENU=1.
"""

import json
import os
from pathlib import Path

from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SimpleSpanProcessor, SpanExporter, SpanExportResult
from pydantic_ai import InstrumentationSettings
from pydantic_ai.capabilities.instrumentation import Instrumentation

SERVICE = "carnets-ia-veille"


class JsonlExporter(SpanExporter):
    def __init__(self, path: Path):
        self.path = path

    def export(self, spans) -> SpanExportResult:
        with self.path.open("a", encoding="utf-8") as handle:
            for span in spans:
                handle.write(json.dumps(json.loads(span.to_json()), ensure_ascii=False) + "\n")
        return SpanExportResult.SUCCESS


def tracer_provider(folder: Path | None) -> TracerProvider:
    provider = TracerProvider(resource=Resource.create({"service.name": SERVICE}))
    if folder is not None:
        provider.add_span_processor(SimpleSpanProcessor(JsonlExporter(folder / "traces.jsonl")))
    if os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT"):
        try:
            from opentelemetry.exporter.otlp.proto.http.trace_exporter import (  # pyright: ignore[reportMissingImports]
                OTLPSpanExporter,
            )
        except ImportError:
            print("OTEL_EXPORTER_OTLP_ENDPOINT ignoré : installer l'extra otlp.")
        else:
            provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    return provider


def instrumentation(provider: TracerProvider, include_content: bool) -> Instrumentation:
    """Capacité PydanticAI qui émet les spans GenAI (modèle, tokens, coût) dans ce fournisseur de traces."""
    return Instrumentation(
        InstrumentationSettings(tracer_provider=provider, include_content=include_content, include_binary_content=False)
    )
