"""OpenTelemetry setup: traces and logs over OTLP/HTTP to the collector.

Metrics are exposed separately in Prometheus format (`/metrics`), scraped by Prometheus.
When OTEL_ENABLED=false the global no-op tracer is used and nothing is exported.
"""

from __future__ import annotations

import logging
from collections.abc import Callable

from opentelemetry import trace
from sqlalchemy.ext.asyncio import AsyncEngine

from app.config import Settings

logger = logging.getLogger(__name__)


def setup_telemetry(
    settings: Settings, service: str, *, engine: AsyncEngine | None = None
) -> Callable[[], None]:
    if not settings.otel_enabled:
        return lambda: None
    from opentelemetry._logs import set_logger_provider
    from opentelemetry.exporter.otlp.proto.http._log_exporter import OTLPLogExporter
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
    from opentelemetry.instrumentation.logging.handler import LoggingHandler
    from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor
    from opentelemetry.sdk.logs import LoggerProvider
    from opentelemetry.sdk.logs.export import BatchLogRecordProcessor
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor

    endpoint = settings.otel_exporter_otlp_endpoint.rstrip("/")
    resource = Resource.create(
        {
            "service.name": service,
            "service.namespace": settings.service_name,
            "deployment.environment": settings.app_env,
        }
    )
    tracer_provider = TracerProvider(resource=resource)
    tracer_provider.add_span_processor(
        BatchSpanProcessor(OTLPSpanExporter(endpoint=f"{endpoint}/v1/traces"))
    )
    trace.set_tracer_provider(tracer_provider)

    logger_provider = LoggerProvider(resource=resource)
    logger_provider.add_log_record_processor(
        BatchLogRecordProcessor(OTLPLogExporter(endpoint=f"{endpoint}/v1/logs"))
    )
    set_logger_provider(logger_provider)
    logging.getLogger().addHandler(
        LoggingHandler(level=logging.INFO, logger_provider=logger_provider)
    )

    HTTPXClientInstrumentor().instrument()  # type: ignore[no-untyped-call]
    if engine is not None:
        SQLAlchemyInstrumentor().instrument(engine=engine.sync_engine)  # type: ignore[no-untyped-call]
    logger.info("telemetry enabled", extra={"otlp_endpoint": endpoint, "service_name": service})

    def shutdown() -> None:
        tracer_provider.shutdown()
        logger_provider.shutdown()

    return shutdown
