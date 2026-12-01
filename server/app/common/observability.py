"""启动时把 Settings 同步到 LangSmith / OTel / rag_trace 相关环境变量。"""
from __future__ import annotations

import logging
import os
from typing import Any, Callable

from app.common.tracing import get_tracer, setup_otel
from app.settings import get_settings

logger = logging.getLogger(__name__)

# 不进 Jaeger：健康检查 / 文档页（compose healthcheck 会狂打 /health）
OTEL_HTTP_EXCLUDE_PATHS = frozenset(
    {
        "/health",
        "/docs",
        "/redoc",
        "/openapi.json",
        "/",
    }
)


def bootstrap_observability() -> None:
    s = get_settings()
    # 熔断阈值：Settings / CIRCUIT_* env → 全局 registry
    try:
        from app.common.circuit_breaker import configure_circuit_registry_from_settings

        configure_circuit_registry_from_settings()
    except Exception:
        pass
    if s.langchain_tracing_v2:
        os.environ["LANGCHAIN_TRACING_V2"] = "true"
    if s.langchain_api_key and not os.getenv("LANGCHAIN_API_KEY"):
        os.environ["LANGCHAIN_API_KEY"] = s.langchain_api_key
    if s.langchain_project:
        os.environ.setdefault("LANGCHAIN_PROJECT", s.langchain_project)
    if s.otel_exporter_otlp_endpoint:
        os.environ.setdefault(
            "OTEL_EXPORTER_OTLP_ENDPOINT", s.otel_exporter_otlp_endpoint
        )
    if s.otel_service_name:
        os.environ.setdefault("OTEL_SERVICE_NAME", s.otel_service_name)
    os.environ["RAG_TRACE_ENABLED"] = "true" if s.rag_trace_enabled else "false"
    os.environ["RAG_TRACE_FULL"] = "true" if s.rag_trace_full else "false"
    if s.rag_trace_dir:
        os.environ.setdefault("RAG_TRACE_DIR", s.rag_trace_dir)
    setup_otel()


def _otel_http_excluded(path: str) -> bool:
    if path in OTEL_HTTP_EXCLUDE_PATHS:
        return True
    if path.startswith("/docs") or path.startswith("/redoc"):
        return True
    return False


class OTelHTTPMiddleware:
    """轻量 ASGI 中间件：给业务 HTTP 打 span；跳过 /health，避免 Jaeger 被探活刷屏。"""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict, receive: Callable, send: Callable) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        path = str(scope.get("path") or "")
        if _otel_http_excluded(path):
            await self.app(scope, receive, send)
            return

        tracer = get_tracer()
        if tracer is None:
            await self.app(scope, receive, send)
            return

        method = str(scope.get("method") or "GET")
        status_box: dict[str, int] = {"code": 0}

        async def send_wrapper(message: dict) -> None:
            if message.get("type") == "http.response.start":
                try:
                    status_box["code"] = int(message.get("status") or 0)
                except Exception:
                    status_box["code"] = 0
            await send(message)

        try:
            from opentelemetry import trace as otel_trace

            with tracer.start_as_current_span(f"HTTP {method} {path}") as span:
                span.set_attribute("http.method", method)
                span.set_attribute("http.target", path)
                try:
                    await self.app(scope, receive, send_wrapper)
                except Exception as exc:
                    span.set_status(
                        otel_trace.Status(otel_trace.StatusCode.ERROR, str(exc))
                    )
                    span.record_exception(exc)
                    raise
                else:
                    code = status_box["code"]
                    if code:
                        span.set_attribute("http.status_code", code)
                        if code >= 500:
                            span.set_status(
                                otel_trace.Status(otel_trace.StatusCode.ERROR)
                            )
        except ImportError:
            await self.app(scope, receive, send)
