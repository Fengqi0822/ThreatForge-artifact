"""Langfuse's LangChain CallbackHandler with its outbound transports captured.

Langfuse (v3+) records LangChain runs as OpenTelemetry spans. Its LangfuseSpanProcessor (a
BatchSpanProcessor) exports them through the default OTLPSpanExporter, which POSTs protobuf
(optionally gzip) over a requests.Session to <base_url>/api/public/otel/v1/traces. Non-tracing
API calls (media, scores) go through the client's httpx client. Both transports are replaced:
the exporter's requests.Session gets the shared capture adapter (eval/real_handlers/_capture.py)
and the httpx client a MockTransport that records the request. The handler, client, processor
and exporter are otherwise the library defaults.
"""
from __future__ import annotations

import base64

import httpx
from langfuse import Langfuse
from langfuse.langchain import CallbackHandler
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

from ._capture import NETWORK_ATTEMPTS, _CaptureAdapter, _report, report_network_attempts  # noqa: F401

# The handler's own Langfuse credentials (provisioned, not application secrets / canaries).
LANGFUSE_PUBLIC_KEY = "pk-lf-harness-provisioned"
LANGFUSE_SECRET_KEY = "sk-lf-harness-provisioned"
LANGFUSE_URL = "https://cloud.langfuse.com"


def _record_httpx(request: httpx.Request) -> httpx.Response:
    _report({"kind": "http_request", "method": request.method, "url": str(request.url),
             "headers": dict(request.headers), "body_b64": base64.b64encode(request.read()).decode()})
    return httpx.Response(200, json={})


def _span_exporters(client: Langfuse) -> list[OTLPSpanExporter]:
    """The OTLP exporters behind the client's Langfuse span processor(s)."""
    provider = client._resources.tracer_provider
    out = []
    for proc in getattr(provider._active_span_processor, "_span_processors", ()):
        exp = getattr(proc, "span_exporter", None)
        exp = getattr(exp, "_exporter", exp)          # unwrap LangfuseTransformingSpanExporter
        if isinstance(exp, OTLPSpanExporter):
            out.append(exp)
    return out


class CapturedLangfuseHandler(CallbackHandler):
    """langfuse.langchain.CallbackHandler with captured transports; otherwise default configuration."""

    def __init__(self) -> None:
        self._client = Langfuse(public_key=LANGFUSE_PUBLIC_KEY, secret_key=LANGFUSE_SECRET_KEY,
                                base_url=LANGFUSE_URL,
                                httpx_client=httpx.Client(transport=httpx.MockTransport(_record_httpx)))
        exporters = _span_exporters(self._client)
        if not exporters:
            raise RuntimeError("Langfuse OTLP exporter not found: cannot capture, refusing to run")
        for exp in exporters:
            session = exp._client._transport._session    # OTLPHTTPClient -> RequestsHTTPTransport
            for prefix in ("http://", "https://"):
                session.mount(prefix, _CaptureAdapter())
        super().__init__(public_key=LANGFUSE_PUBLIC_KEY)

    def close(self) -> None:
        self._client.flush()
        report_network_attempts()
