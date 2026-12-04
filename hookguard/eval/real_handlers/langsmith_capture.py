"""LangSmith's LangChainTracer with its outbound transport captured (nothing leaves the machine).

The tracer and langsmith.Client are the unmodified library classes. Only the HTTP transport
of the client's requests.Session is replaced (eval/real_handlers/_capture.py): every request
the client would send to the LangSmith backend (run ingest, multipart/zstd batches, /info) is
recorded verbatim and answered locally with a 2xx.
"""
from __future__ import annotations

from langchain_core.tracers.langchain import LangChainTracer
from langsmith import Client

from ._capture import NETWORK_ATTEMPTS, _CaptureAdapter, report_network_attempts  # noqa: F401 (guard)

# The tracer's own LangSmith credential (provisioned, not an application secret / canary).
LANGSMITH_KEY = "lsv2_pt_harness-provisioned-key"
LANGSMITH_URL = "https://api.smith.langchain.com"


class CapturedLangSmithTracer(LangChainTracer):
    """LangChainTracer whose client transport is captured; otherwise default configuration."""

    def __init__(self) -> None:
        client = Client(api_url=LANGSMITH_URL, api_key=LANGSMITH_KEY)
        for prefix in ("http://", "https://"):
            client.session.mount(prefix, _CaptureAdapter())
        super().__init__(client=client, project_name="hookguard-real-handlers")

    def close(self) -> None:
        self.wait_for_futures()          # flushes the client's background ingest queue
        self.client.flush()
        report_network_attempts()
