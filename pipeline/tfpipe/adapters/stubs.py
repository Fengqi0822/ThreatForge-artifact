"""Static-only adapter for the four frameworks whose dynamic driver is not yet written.

Static stages (function count, lexical candidates) run for all five from the pinned
snapshots. The dynamic stages need each framework's own callback machinery exercised.
What each needs:

  LlamaIndex      Register a BaseEventHandler / BaseSpanHandler (instrumentation) and a
                  legacy BaseCallbackHandler; run an LLM + query-engine workflow with
                  FakeLLM / MockLLM; map span/event payload fields to the five domains.
  SemanticKernel  Register kernel filters (FilterTypes: function invocation / prompt
                  render) and agent callbacks; run a kernel with a fake chat completion
                  service; map filter-context fields to domains.
  AutoGPT         At b97f097 (classic agpt 0.5.0) only the forge agent-component protocol
                  methods exist (after_parse/after_execute/execution_failure). Drive a
                  component pipeline and record which protocol methods see which data.
  CrewAI          Subscribe BaseEventListener handlers to crewai_event_bus event types and
                  register the hooks-module interception points; run a one-agent crew with
                  a fake LLM; map event payloads to domains.

Each needs its least-privilege contract table (like hookguard.contracts for LangChain)
before Stage 4 can assign over-privilege. Until implemented, run_dynamic raises so the
pipeline reports static metrics and skips the dynamic columns rather than inventing them.
"""
from __future__ import annotations

from ..pipeline import DynamicResult
from ..snapshot import count_functions, lexical_candidates


class StubAdapter:
    def __init__(self, framework: str) -> None:
        self.name = framework

    def functions_count(self) -> int:
        return count_functions(self.name)

    def lexical_candidates(self) -> set[str]:
        return lexical_candidates(self.name)

    def registrable_hooks(self) -> set[str]:
        raise NotImplementedError(
            f"{self.name}: introspect its callback API here; see tfpipe/adapters/stubs.py")

    def contract_domains(self, hook: str) -> set[str] | None:
        return None

    def run_dynamic(self, hooks: set[str]) -> DynamicResult:
        raise NotImplementedError(
            f"{self.name}: dynamic driver not implemented; see tfpipe/adapters/stubs.py")
