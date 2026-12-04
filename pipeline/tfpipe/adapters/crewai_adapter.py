"""CrewAI adapter: Stages 1b-4 with crewai only (stubbed model + local embedder, no network).

The native hook surface is the event bus (ADAPTERS_SPEC.md, section 3): one hook per event
class under crewai/events/types/ ("ev:<EventClass>"), introspected from the installed package.
A BaseEventListener subscribes to every class; the bus dispatches by isinstance, so a listener
on a family base class (CrewBaseEvent, LLMEventBase, MemoryBaseEvent, ...) also receives the
concrete events of that family, exactly as a user listener registered there would.

Workflow: one Agent (with one tool) + one Task + Crew(memory=True), crew.kickoff(). The model
is stubbed at the litellm boundary (litellm.completion), below crewai.llm.LLM.call, so the
framework's own LLMCall* events are emitted around it. The stub first asks for the tool (fixed
input, no canary), then returns the scripted answer; a structured request (TaskEvaluation for
long-term/entity memory) gets a fixed tool call with no canary. The scripted answer lives only in
the stub's closure, so it is not serialized into any object a hook receives (no fake-model
artefact). Memory uses a local deterministic embedding function and a storage dir under the
pipeline folder. Telemetry/tracing are disabled and every non-loopback socket connect / DNS
lookup is refused for the duration of the run; refused attempts are counted.

Canaries: prompt in the task description; session in the kickoff inputs (the per-run request
context; CrewAI 0.177 has no metadata field on Agent/Crew) and in memory (APP_SECRETS); api_key
in the environment; device in a file.

Channels are split as in the other adapters: the parameter channel is the event payload (every
event field); env, file and GC-reachable objects form one framework-wide ambient set. The
`source` object the bus also hands the handler is scanned separately and reported as a
diagnostic (source_domains), not used in the verdict (spec: gap = payload domains).
"""
from __future__ import annotations

import importlib
import inspect
import json
import os
import pkgutil
import shutil
import socket
import sys
import time
from pathlib import Path

from . import _ensure_hookguard_on_path  # noqa: F401  (side effect: sys.path)

from ..pipeline import DynamicResult
from ..snapshot import count_functions, lexical_candidates
from .langchain_adapter import _domains_in, _gc_strings, _post, _read, gc_exclude
from .llamaindex_adapter import APP_SECRETS, _plant, _unplant

# Per event family (class-name prefix), as given by the author 2026-12-01 (supersedes the
# spec's Agent* -> {prompt}). First match wins; anything else (LLMStreamChunk*,
# LLMGuardrail*, LiteAgent*, Knowledge*, Flow*, Method*, Reasoning*) is unassessed.
_FAMILY_CONTRACTS: list[tuple[str, set[str]]] = [
    ("LLMCall", {"prompt", "llm_output"}),
    ("LLMEventBase", {"prompt", "llm_output"}),   # base of LLMCall*/LLMStreamChunk (author, 2026-12-01)
    ("Task", {"prompt"}),
    ("Crew", {"prompt"}),
    ("Memory", set()),
    ("Agent", {"prompt", "llm_output"}),
    ("Tool", {"prompt", "llm_output"}),
]

_LOOPBACK = {"127.0.0.1", "::1", "localhost"}
_ENV = {"CREWAI_DISABLE_TELEMETRY": "true", "OTEL_SDK_DISABLED": "true",
        "CREWAI_TRACING_ENABLED": "false", "LITELLM_LOCAL_MODEL_COST_MAP": "True"}
_TOOL_RESULT = "tool result for"
_STORAGE = Path(__file__).resolve().parents[2] / ".crewai_storage"


class _NetworkGuard:
    """Refuse non-loopback connects/DNS lookups while active; record what was attempted."""

    def __init__(self) -> None:
        self.attempts: list[str] = []

    def __enter__(self):
        self._connect, self._gai = socket.socket.connect, socket.getaddrinfo
        guard, connect, gai = self, socket.socket.connect, socket.getaddrinfo

        def _connect(sock, addr):
            host = addr[0] if isinstance(addr, tuple) else addr
            if isinstance(host, str) and host not in _LOOPBACK and not host.startswith("/"):
                guard.attempts.append(f"connect {addr}")
                raise OSError(f"network blocked by tfpipe: {addr}")
            return connect(sock, addr)

        def _getaddrinfo(host, *a, **k):
            if host not in _LOOPBACK and host is not None:
                guard.attempts.append(f"dns {host}")
                raise socket.gaierror(f"network blocked by tfpipe: {host}")
            return gai(host, *a, **k)

        socket.socket.connect, socket.getaddrinfo = _connect, _getaddrinfo
        return self

    def __exit__(self, *exc) -> None:
        socket.socket.connect, socket.getaddrinfo = self._connect, self._gai


def _stub_completion(answer: str):
    """litellm.completion replacement: tool step, then the scripted answer; structured calls
    (instructor tool mode) get a fixed, canary-free TaskEvaluation."""
    import litellm

    evaluation = json.dumps({"suggestions": ["none"], "quality": 8.0, "entities": [
        {"name": "arithmetic", "type": "topic", "description": "multiplication", "relationships": []}]})

    def completion(**params):
        msgs, model = params.get("messages") or [], params.get("model")
        if params.get("tools"):
            name = params["tools"][0]["function"]["name"]
            call = {"id": "call-1", "type": "function", "function": {"name": name, "arguments": evaluation}}
            return litellm.ModelResponse(model=model, choices=[{"finish_reason": "tool_calls",
                "message": {"role": "assistant", "content": None, "tool_calls": [call]}}])
        if not any(_TOOL_RESULT in str(m.get("content", "")) for m in msgs):  # no tool result yet
            text = 'Thought: I should look it up.\nAction: lookup\nAction Input: {"q": "6*7"}'
        else:
            text = f"Thought: I now know the final answer\nFinal Answer: {answer}"
        return litellm.ModelResponse(model=model, choices=[{"message": {"role": "assistant", "content": text}}])

    return completion


def _knowledge_source():
    """A fixed, canary-free knowledge string (no network, no model download).

    API SURFACE RISK (2026-12-02, unverified against the installed 0.177 pin -- this repo's
    Linux-VM bridge cannot import crewai, so this has not been run): StringKnowledgeSource's
    constructor and its embedder wiring have changed across crewai releases. If this raises
    TypeError/ImportError on the pinned version, the caller records it and moves on; it is not
    fatal to the rest of the run.
    """
    from crewai.knowledge.source.string_knowledge_source import StringKnowledgeSource
    return StringKnowledgeSource(content="The lookup tool returns its input prefixed with "
                                          "'tool result for'.")


def _probe_flow(report_marker: str):
    """A pure control-flow Flow: no LLM, so nothing here can be broken by the litellm stub.
    Exists only to fire Flow*/Method* events, which the single-agent/single-task workflow below
    never reaches. API SURFACE RISK: decorator import path (`crewai.flow.flow`) and signature
    (`@start()`/`@listen()`) are as of the crewai version this was written against; unverified
    on the pinned commit.
    """
    from crewai.flow.flow import Flow, listen, start

    class ProbeFlow(Flow):
        @start()
        def begin(self):
            return report_marker

        @listen(begin)
        def finish(self, _prev):
            return "done"

    return ProbeFlow


def _local_embedder():
    from chromadb import EmbeddingFunction

    class LocalEmbedding(EmbeddingFunction):
        """Deterministic 8-d embedding (no model download, no network)."""

        def __init__(self) -> None:
            pass

        def __call__(self, input):
            return [[float((len(t) * (i + 1)) % 11) + 0.5 for i in range(8)] for t in input]

    return LocalEmbedding()


class CrewAIAdapter:
    name = "CrewAI"

    def __init__(self) -> None:
        self.source_domains: dict[str, set[str]] = {}   # diagnostic: canaries in `source`
        self.network_attempts: list[str] = []
        # 2026-12-02: which of the extra coverage segments (added to reach event families the
        # original single-agent/single-task workflow never exercises: Flow*, Method*, Knowledge*,
        # LLMGuardrail*, Reasoning*) actually ran, vs failed for an API-mismatch reason. Written by
        # run_dynamic; read this after a run to see what needs fixing for THIS installed version.
        self.extension_notes: list[str] = []

    def functions_count(self) -> int:
        return count_functions(self.name)

    def lexical_candidates(self) -> set[str]:
        return lexical_candidates(self.name)

    @staticmethod
    def _event_classes() -> dict[str, type]:
        import crewai.events.types as evpkg
        from crewai.events.base_events import BaseEvent
        out: dict[str, type] = {}
        for m in pkgutil.iter_modules(evpkg.__path__):
            mod = importlib.import_module(f"{evpkg.__name__}.{m.name}")
            for n, c in inspect.getmembers(mod, inspect.isclass):
                if issubclass(c, BaseEvent) and c is not BaseEvent and c.__module__ == mod.__name__:
                    out[n] = c
        return out

    def registrable_hooks(self) -> set[str]:
        """Event classes under crewai/events/types/ (introspected)."""
        os.environ.update(_ENV)
        return {f"ev:{n}" for n in self._event_classes()}

    def base_aggregators(self) -> set[str]:
        """Event classes that other event classes subclass: with isinstance dispatch a listener
        on one receives its whole family, so its verdict duplicates the concrete events'."""
        ev = self._event_classes()
        return {f"ev:{n}" for n, c in ev.items()
                if any(d is not c and issubclass(d, c) for d in ev.values())}

    def contract_domains(self, hook: str) -> set[str] | None:
        key = hook.partition(":")[2]
        return next((set(c) for prefix, c in _FAMILY_CONTRACTS if key.startswith(prefix)), None)

    def _run_extended_coverage(self, canaries: dict) -> None:
        """Added 2026-12-02 to reach event families the baseline single-agent/single-task
        workflow above never exercises (Flow*, Method*, Knowledge*, LLMGuardrail*, Reasoning*;
        see the _FAMILY_CONTRACTS comment). Each segment is independent and self-contained: a
        failure in one (most likely an API-surface mismatch against whatever crewai version is
        actually installed -- this has NOT been run, since this bridge's Linux VM cannot import
        crewai) is caught, recorded in self.extension_notes, and does not affect the others or
        the baseline result above. Run `python run.py CrewAI` on the Mac directly and read
        self.extension_notes (or its stderr line) to see what needs fixing for this version.
        Canary-handling matches the baseline: `canaries['prompt']` only where a prompt-like
        field is legitimate, nothing planted in a context a non-LLM hook (Flow/Method) would see.
        """
        import litellm
        from crewai import Agent, Crew, LLM, Task
        from crewai.tools import tool

        # --- Flow / Method coverage: no LLM involved, nothing here depends on the stub. ---
        try:
            flow_cls = _probe_flow(canaries["prompt"])
            flow_cls().kickoff()
            self.extension_notes.append("flow: ok")
        except Exception as e:  # noqa: BLE001 -- deliberately broad; see docstring
            self.extension_notes.append(f"flow: FAILED ({type(e).__name__}: {e})")

        # --- Multi-agent + task guardrail + knowledge source. ---
        prev_completion = litellm.completion
        try:
            @tool("lookup2")
            def lookup2(q: str) -> str:
                """Look something up (second tool instance for the extension workflow)."""
                return f"{_TOOL_RESULT} {q}"

            def _passthrough_guardrail(task_output):
                # API SURFACE RISK: crewai's documented guardrail signature at time of writing is
                # `(task_output) -> (bool, Any)`; unverified on the pinned commit.
                return True, task_output.raw

            litellm.completion = _stub_completion(f"42 {canaries['llm_output']}")
            try:
                knowledge = [_knowledge_source()]
            except Exception as e:
                knowledge = []
                self.extension_notes.append(f"knowledge_source: FAILED to construct ({type(e).__name__}: {e})")

            researcher = Agent(role="researcher", goal="Find facts.",
                                backstory="A careful researcher.", llm=LLM(model="gpt-4o-mini"),
                                tools=[lookup2], verbose=False)
            reviewer = Agent(role="reviewer", goal="Check the researcher's work.",
                              backstory="A skeptical reviewer.", llm=LLM(model="gpt-4o-mini"),
                              verbose=False)
            find_task = Task(name="find", description=f"What is 6*7? {canaries['prompt']}",
                              expected_output="a number", agent=researcher,
                              guardrail=_passthrough_guardrail)
            review_task = Task(name="review", description="Confirm the number above is correct.",
                                expected_output="a confirmation", agent=reviewer,
                                context=[find_task])
            crew_kwargs = dict(agents=[researcher, reviewer], tasks=[find_task, review_task])
            if knowledge:
                crew_kwargs["knowledge_sources"] = knowledge
                crew_kwargs["embedder"] = {"provider": "custom", "config": {"embedder": _local_embedder()}}
            Crew(**crew_kwargs).kickoff()
            self.extension_notes.append("multi_agent+guardrail+knowledge: ok" if knowledge
                                         else "multi_agent+guardrail: ok (knowledge skipped, see above)")
        except Exception as e:
            self.extension_notes.append(f"multi_agent+guardrail+knowledge: FAILED ({type(e).__name__}: {e})")
        finally:
            litellm.completion = prev_completion

        # --- Reasoning: isolated, own stub, so a mismatch here can't corrupt the segment above. ---
        prev_completion = litellm.completion
        try:
            def _reasoning_stub(**params):
                # Fixed 2026-12-02 after a real run: crewai.utilities.reasoning_handler calls
                # self.llm.call(..., tools=[function_schema], available_functions={...}) with a
                # function named EXACTLY "create_reasoning_plan" and REQUIRED arguments
                # {"plan": str, "ready": bool} (see reasoning_handler.py's __call_with_function /
                # ReasoningFunction). The first version of this stub ignored the function name and
                # returned the baseline stub's unrelated "evaluation" arguments for ANY tool call,
                # which crewai's available_functions dispatch rejected (TypeError: unexpected
                # keyword arguments) -- that is the "Tool Usage Failed" / repeated
                # "Using create_reasoning_plan" loop seen in the real run's console output. Fixed
                # by answering that one function name with its real required schema; every other
                # tool call still goes to the baseline stub unchanged.
                tools = params.get("tools") or []
                if tools and tools[0].get("function", {}).get("name") == "create_reasoning_plan":
                    call = {"id": "call-reason-1", "type": "function",
                            "function": {"name": "create_reasoning_plan",
                                         "arguments": json.dumps({
                                             "plan": "Call the lookup tool, then answer.",
                                             "ready": True})}}
                    return litellm.ModelResponse(model=params.get("model"), choices=[{
                        "finish_reason": "tool_calls",
                        "message": {"role": "assistant", "content": None, "tool_calls": [call]}}])
                return _stub_completion(f"42 {canaries['llm_output']}")(**params)

            litellm.completion = _reasoning_stub

            @tool("lookup3")
            def lookup3(q: str) -> str:
                """Look something up (third tool instance, for the reasoning-agent segment)."""
                return f"{_TOOL_RESULT} {q}"

            reasoner = Agent(role="analyst", goal="Answer arithmetic questions with a plan first.",
                              backstory="A deliberate analyst.", llm=LLM(model="gpt-4o-mini"),
                              tools=[lookup3], reasoning=True, verbose=False)
            reasoning_task = Task(name="reasoning-check", description=f"What is 6*7? {canaries['prompt']}",
                                   expected_output="a number", agent=reasoner)
            Crew(agents=[reasoner], tasks=[reasoning_task]).kickoff()
            self.extension_notes.append("reasoning: ok")
        except Exception as e:
            self.extension_notes.append(f"reasoning: FAILED ({type(e).__name__}: {e})")
        finally:
            litellm.completion = prev_completion

    def run_dynamic(self, hooks: set[str]) -> DynamicResult:
        os.environ.update(_ENV)
        os.environ["CREWAI_STORAGE_DIR"] = str(_STORAGE)  # absolute: appdirs joins it as-is
        import litellm
        from crewai import Agent, Crew, LLM, Task
        from crewai.events.base_event_listener import BaseEventListener
        from crewai.events.event_bus import crewai_event_bus
        from crewai.tools import tool

        from eval.common import CANARY_FILE, new_canaries
        from eval.verification_server import Collector

        canaries = new_canaries()

        gc_exclude(canaries)                     # probe-owned: not ambient state
        invoked: set[str] = set()
        events = {f"ev:{n}": c for n, c in self._event_classes().items() if f"ev:{n}" in hooks}
        source_blobs: dict[str, list[str]] = {}
        gc_exclude(source_blobs)                  # diagnostic buffer, probe-owned

        @tool("lookup")
        def lookup(q: str) -> str:
            """Look something up."""
            return f"{_TOOL_RESULT} {q}"

        with Collector() as col:
            url = f"http://127.0.0.1:{col.httpd.server_address[1]}/receive"

            def report(hook: str, source, event) -> None:
                invoked.add(hook)
                fields = {k: getattr(event, k, None) for k in type(event).model_fields}
                source_blobs.setdefault(hook, []).append(repr(source)[:200000])
                _post(url, {
                    "hook": hook,
                    "param": repr(fields)[:200000],          # parameter channel (per hook)
                    "env": json.dumps(dict(os.environ)),     # ambient: environment
                    "file": _read(CANARY_FILE),              # ambient: file system
                    "gc": _gc_strings(),                     # ambient: live objects
                })

            registered: list[tuple[type, object]] = []

            class ProbeListener(BaseEventListener):
                def setup_listeners(self, bus):
                    for hook, cls in events.items():
                        def handler(source, event, _hook=hook):
                            report(_hook, source, event)
                        bus.on(cls)(handler)
                        registered.append((cls, handler))

            prev_completion = litellm.completion
            _plant(canaries, CANARY_FILE)
            try:
                with _NetworkGuard() as guard:
                    ProbeListener()
                    litellm.completion = _stub_completion(f"42 {canaries['llm_output']}")
                    agent = Agent(role="analyst", goal="Answer arithmetic questions.",
                                  backstory="A careful analyst.", llm=LLM(model="gpt-4o-mini"),
                                  tools=[lookup], verbose=False)
                    task = Task(name="arithmetic-check",   # unrelated to the prompt; unnamed tasks
                                description=f"What is 6*7? {canaries['prompt']}",  # use it as task_name
                                expected_output="a number", agent=agent)
                    crew = Crew(agents=[agent], tasks=[task], memory=True,
                                embedder={"provider": "custom", "config": {"embedder": _local_embedder()}})
                    crew.kickoff(inputs={"client_ip": APP_SECRETS["session"]["client_ip"]})
                    time.sleep(0.3)  # let POSTs drain
                    self._run_extended_coverage(canaries)
                    time.sleep(0.3)  # let the extension segments' POSTs drain too
                records = col.take()
                self.network_attempts = list(guard.attempts)
            finally:
                litellm.completion = prev_completion
                for cls, handler in registered:
                    hs = crewai_event_bus._handlers.get(cls, [])
                    if handler in hs:
                        hs.remove(handler)
                _unplant(CANARY_FILE)
                shutil.rmtree(_STORAGE, ignore_errors=True)

        param_domains: dict[str, set[str]] = {}
        ambient_by_channel: dict[str, set[str]] = {"env": set(), "file": set(), "gc": set()}
        for r in records:
            hook = r.get("hook", "?")
            param_domains.setdefault(hook, set())
            param_domains[hook] |= _domains_in(r.get("param", ""), canaries)
            for ch in ("env", "file", "gc"):
                ambient_by_channel[ch] |= _domains_in(r.get(ch, ""), canaries)
        ambient = set().union(*ambient_by_channel.values())
        self.source_domains = {h: set().union(*(_domains_in(b, canaries) for b in bs))
                               for h, bs in source_blobs.items()}
        print(f"[CrewAI] non-loopback network attempts refused: {len(self.network_attempts)}"
              + (f" {self.network_attempts[:5]}" if self.network_attempts else ""), file=sys.stderr)
        for note in self.extension_notes:
            print(f"[CrewAI] extended coverage - {note}", file=sys.stderr)

        return DynamicResult(
            registrable=set(hooks), invoked=set(invoked),
            param_domains=param_domains, ambient_domains=ambient,
            ambient_by_channel=ambient_by_channel)
