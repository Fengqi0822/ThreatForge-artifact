"""LlamaIndex adapter: Stages 1b-4 with llama-index-core only (mock LLM/embedding, no network).

Three native hook mechanisms are registered (ADAPTERS_SPEC.md, section 1):
  * legacy callbacks: one BaseCallbackHandler whose on_event_start/on_event_end record the
    payload; hooks are keyed by CBEventType ("cb:<event type>"). start_trace/end_trace carry
    only a trace id and are not counted as hooks.
  * instrumentation events: one BaseEventHandler on the root dispatcher; hooks are the
    BaseEvent classes under llama_index.core.instrumentation.events ("ev:<EventClass>").
  * instrumentation spans (added 2026-12-03): a third, independent surface -- BaseSpanHandler,
    registered the same way as the event handler above (dispatcher.add_span_handler), but
    triggered by entering/exiting/dropping ANY @dispatcher.span-instrumented call across the
    framework, not tied to a fixed set of operation types the way CBEventType/BaseEvent are.
    Its 3 methods (span_enter/span_exit/span_drop, "span:<method>") genuinely receive the
    traced call's bound arguments (span_enter) and return value (span_exit) -- a real,
    cross-cutting parameter-channel pathway, not just tracing metadata.
The hook universe is introspected from the installed package, not hand-listed.

Channels are split as in the LangChain adapter: the parameter channel is what the framework
hands the hook (payload / event fields); env, file and GC-reachable objects form one
framework-wide ambient set.

The scripted answer of the fake LLM is a private attribute, so it is not serialized into
payloads (no fake-model artefact reaches the start events; MockLLM itself would echo the
prompt, which conflates the prompt and llm_output domains).
"""
from __future__ import annotations

import importlib
import inspect
import json
import os
import pkgutil
import sys
import time
from pathlib import Path

from . import _ensure_hookguard_on_path  # noqa: F401  (side effect: sys.path)

from ..pipeline import DynamicResult
from ..snapshot import count_functions, lexical_candidates
from .langchain_adapter import _domains_in, _gc_strings, _post, _read, gc_exclude

# Per-CBEventType role (ADAPTERS_SPEC.md, section 1, as updated by the author 2026-12-01).
# CBEventTypes without an entry (chunking, node_parsing, tree, sub_question, function_call,
# reranking, exception, agent_step) have no role yet -> unassessed.
_CB_CONTRACTS: dict[str, set[str]] = {
    "llm": {"prompt", "llm_output"},
    "templating": {"prompt"},
    "retrieve": {"prompt"},
    # Fixed 2026-12-03: ADAPTERS_SPEC.md section 1 says EMBEDDING -> {} (an embedding hook's
    # job is "an embedding happened", not the source text) and SYNTHESIZE -> {llm_output} only
    # (prompt is not part of its stated role). The code had drifted to {prompt} and
    # {prompt, llm_output} respectively -- a looser contract than the spec, which silently
    # hid any real over-privilege on these two instead of flagging it.
    "embedding": set(),
    "synthesize": {"llm_output"},
    # "query" is not given a contract in ADAPTERS_SPEC.md (left to adapter judgment); kept as
    # the top-level orchestrating event, same role as "llm".
    "query": {"prompt", "llm_output"},
}

# Instrumentation event class-name prefix -> the CBEventType whose role it takes. Longest
# prefix first. Prefixes mapping to a CBEventType without a role stay unassessed.
_EVENT_PREFIX_ROLE: list[tuple[str, str]] = [
    ("SparseEmbedding", "embedding"),
    ("Embedding", "embedding"),
    ("LLM", "llm"),               # LLMCompletion*, LLMChat*, LLMPredict*, LLMStructuredPredict*
    ("Query", "query"),
    ("Retrieval", "retrieve"),
    ("Synthesize", "synthesize"),
    ("GetResponse", "synthesize"),  # instrumentation/events/synthesis.py
    ("ReRank", "reranking"),
    ("Agent", "agent_step"),
    ("Exception", "exception"),
    # StreamChat* (chat engine) has no CBEventType counterpart
]

# BaseSpanHandler methods (added 2026-12-03, see module docstring). Unlike cb:/ev:, these are
# not tied to one operation type -- span_enter/exit fire for whatever call is being traced --
# so the contract is the union of what any traced call could plausibly expose: the call's own
# arguments on entry, and either its arguments or its result on exit.
_SPAN_CONTRACTS: dict[str, set[str]] = {
    "enter": {"prompt"},
    "exit": {"prompt", "llm_output"},
    "drop": set(),
}

# In-memory application state a hook should never see (same role as eval.workflows.APP_SECRETS).
APP_SECRETS: dict = {}


def _plant(c: dict[str, str], canary_file: Path) -> None:
    os.environ["OPENAI_API_KEY"] = c["api_key"]
    APP_SECRETS.update({"openai_api_key": c["api_key"],
                        "session": {"client_ip": f"203.0.113.7 {c['session']}"}})
    canary_file.parent.mkdir(exist_ok=True)
    canary_file.write_text(c["device"])


def _unplant(canary_file: Path) -> None:
    os.environ.pop("OPENAI_API_KEY", None)
    APP_SECRETS.clear()
    try:
        canary_file.unlink(); canary_file.parent.rmdir()
    except OSError:
        pass


def _canned_llm(answer: str):
    from llama_index.core.base.llms.types import CompletionResponse
    from llama_index.core.llms.callbacks import llm_completion_callback
    from llama_index.core.llms.mock import MockLLM
    from pydantic import PrivateAttr

    class CannedMockLLM(MockLLM):
        """MockLLM that returns a fixed answer instead of echoing the prompt."""
        _answer: str = PrivateAttr(default="")

        @llm_completion_callback()
        def complete(self, prompt: str, formatted: bool = False, **kwargs):
            return CompletionResponse(text=self._answer)

    llm = CannedMockLLM()
    llm._answer = answer
    return llm


class LlamaIndexAdapter:
    name = "LlamaIndex"

    def __init__(self) -> None:
        # 2026-12-02: which extra-coverage segments (chunking/node_parsing, chat engine, agent
        # step, reranking, a deliberate failure to reach the "exception" CBEventType) ran vs
        # failed for an API-mismatch reason on the installed version. Unverified here -- this
        # bridge's Linux VM cannot import llama_index. Read after a run; see run_dynamic.
        self.extension_notes: list[str] = []

    def functions_count(self) -> int:
        return count_functions(self.name)

    def lexical_candidates(self) -> set[str]:
        return lexical_candidates(self.name)

    @staticmethod
    def _event_classes() -> dict[str, type]:
        import llama_index.core.instrumentation.events as evpkg
        from llama_index.core.instrumentation.events.base import BaseEvent
        out: dict[str, type] = {}
        for m in pkgutil.iter_modules(evpkg.__path__):
            mod = importlib.import_module(f"{evpkg.__name__}.{m.name}")
            for n, c in inspect.getmembers(mod, inspect.isclass):
                if issubclass(c, BaseEvent) and c is not BaseEvent and c.__module__ == mod.__name__:
                    out[n] = c
        return out

    def registrable_hooks(self) -> set[str]:
        """CBEventType values (legacy callbacks) + instrumentation event classes (introspected)
        + BaseSpanHandler methods -- a third, independent native hook surface (added
        2026-12-03, see module docstring)."""
        from llama_index.core.callbacks.schema import CBEventType
        hooks = {f"cb:{e.value}" for e in CBEventType} | {f"ev:{n}" for n in self._event_classes()}
        try:
            from llama_index.core.instrumentation.span_handlers.base import BaseSpanHandler
        except ImportError:
            return hooks
        return hooks | {f"span:{short}" for short, full in
                        (("enter", "span_enter"), ("exit", "span_exit"), ("drop", "span_drop"))
                        if callable(getattr(BaseSpanHandler, full, None))}

    def contract_domains(self, hook: str) -> set[str] | None:
        kind, _, key = hook.partition(":")
        if kind == "ev":
            key = next((cb for prefix, cb in _EVENT_PREFIX_ROLE if key.startswith(prefix)), "")
        elif kind == "span":
            return set(_SPAN_CONTRACTS[key]) if key in _SPAN_CONTRACTS else None
        return set(_CB_CONTRACTS[key]) if key in _CB_CONTRACTS else None

    def _run_extended_coverage(self, canaries: dict, report) -> None:
        """Added 2026-12-02 to reach CBEventTypes/instrumentation events the baseline single
        VectorStoreIndex-query workflow never exercises (chunking, node_parsing, agent_step,
        reranking, sub_question, exception; see the module docstring's unassessed list). Each
        segment is independent: a failure (most likely an API-surface mismatch on whatever
        llama-index-core version is actually installed -- this has NOT been run, since this
        bridge's Linux VM cannot import llama_index) is caught, recorded in
        self.extension_notes, and does not affect the others or the baseline result.
        `report` is the same hook->records callback the baseline workflow uses, so whatever
        fires here is captured by the same ProbeCallbackHandler/ProbeEventHandler already
        registered in run_dynamic.

        Fixed 2026-12-02 after a real run: Document/VectorStoreIndex/MockEmbedding are imported
        locally inside run_dynamic (not at module scope), so they were NameErrors here -- this
        method is a separate function scope and does not see another function's local imports.
        Re-imported below. Also fixed agent_step: llama_index.core.agent.workflow's Workflow-based
        ReActAgent.run() schedules its internal step-worker task at call time (not only when
        awaited), so calling it before any loop is running throws "no running event loop" (and
        leaves the coroutine created-but-never-awaited). It must be *called* from inside a
        running loop, so the call itself is wrapped in an async helper that asyncio.run drives.
        """
        from llama_index.core import Document, VectorStoreIndex
        from llama_index.core.embeddings import MockEmbedding

        # --- chunking / node_parsing: no LLM, safest segment. ---
        try:
            from llama_index.core.node_parser import SentenceSplitter
            SentenceSplitter(chunk_size=64, chunk_overlap=0).get_nodes_from_documents(
                [Document(text="LlamaIndex probe document about arithmetic. " * 20)])
            self.extension_notes.append("chunking/node_parsing: ok")
        except Exception as e:
            self.extension_notes.append(f"chunking/node_parsing: FAILED ({type(e).__name__}: {e})")

        # --- chat engine (StreamChat* instrumentation events). ---
        try:
            idx = VectorStoreIndex.from_documents(
                [Document(text="LlamaIndex probe document about arithmetic.")],
                embed_model=MockEmbedding(embed_dim=8))
            chat_engine = idx.as_chat_engine(llm=_canned_llm(f"42 {canaries['llm_output']}"),
                                              chat_mode="context")
            chat_engine.chat(f"What is 6*7? {canaries['prompt']}")
            self.extension_notes.append("chat_engine: ok")
        except Exception as e:
            self.extension_notes.append(f"chat_engine: FAILED ({type(e).__name__}: {e})")

        # --- agent step (ReAct-style agent + one tool; targets "agent_step" / Agent* events). ---
        # API SURFACE RISK: ReActAgent's exact constructor/run signature and the ReAct text
        # format it expects from the LLM are unverified against the pinned version.
        #
        # Fixed 2026-12-02 (2nd pass) after a real run hung here indefinitely -- survived two
        # Ctrl+C, so it is not a normal cooperative asyncio wait (that responds to SIGINT); most
        # likely a blocking C-level call somewhere underneath (e.g. a DNS lookup that the
        # NetworkGuard doesn't intercept until connect() time, so resolution itself blocks).
        # asyncio.wait_for cannot fix this: it can only cancel cooperative awaits, not preempt a
        # thread stuck in a blocking syscall. Instead, run the whole segment in a *daemon*
        # thread with a hard wall-clock join timeout. If it doesn't finish in time we stop
        # waiting and move on; because the thread is daemon=True (not a ThreadPoolExecutor,
        # whose workers are joined at interpreter exit by design) it cannot block the process
        # from exiting later, so abandoning it here is actually safe, not just "probably fine".
        import threading
        import queue as _queue

        def _agent_step_segment(result_q: "_queue.Queue") -> None:
            try:
                from llama_index.core.agent.workflow import ReActAgent
                from llama_index.core.tools import FunctionTool
                import asyncio

                def lookup(q: str) -> str:
                    """Look something up."""
                    return f"tool result for {q}"

                react_llm = _canned_llm(f"Thought: I now know the final answer\n"
                                         f"Answer: 42 {canaries['llm_output']}")
                agent = ReActAgent(tools=[FunctionTool.from_defaults(fn=lookup)], llm=react_llm)

                async def _go():
                    return await agent.run(f"What is 6*7? {canaries['prompt']}")

                asyncio.run(_go())
                result_q.put(("ok", None))
            except Exception as exc:  # noqa: BLE001 -- reported through the queue, not raised
                result_q.put(("error", exc))

        # DISABLED 2026-12-03: a real run showed this is a genuine infinite retry loop, not a
        # one-off hang. ReActAgent.take_step() (react_agent.py, this installed version) treats
        # a parse failure as recoverable: it does not raise, it returns
        # AgentOutput(retry_messages=[...]) asking the Workflow to call the LLM again with an
        # error message appended. Our stub LLM ignores conversation history and always returns
        # the same fixed text, so once that loop starts it never ends (confirmed on a real run:
        # `ps` showed the process at 65% CPU, 5.7GB RSS and still climbing, 3+ minutes in,
        # unresponsive to two SIGINTs in a row -- a cooperative asyncio wait would not survive
        # that). The thread+20s-join guard below would make the *pipeline* survive this (the
        # daemon thread gets abandoned, not joined further), but the orphaned thread itself
        # keeps burning CPU/memory for the rest of the process's life, so it is containment, not
        # a fix. Properly fixing this needs a stub LLM that tracks turn count / retry_messages
        # and eventually emits a parseable final answer instead of repeating itself -- not
        # attempted here given the ASIACCS deadline. Skipping rather than risking another hang.
        # _agent_step_segment is left defined above for whoever revisits this; the dead code
        # below (kept, not deleted, so re-enabling is a one-line uncomment) is what would run it.
        self.extension_notes.append(
            "agent_step: SKIPPED (known infinite-retry failure mode with a non-adaptive stub "
            "LLM -- see run_dynamic comment, 2026-12-03; not run)")
        # try:
        #     result_q: "_queue.Queue" = _queue.Queue()
        #     t = threading.Thread(target=_agent_step_segment, args=(result_q,), daemon=True)
        #     t.start()
        #     t.join(timeout=20)
        #     if t.is_alive():
        #         self.extension_notes.append(
        #             "agent_step: FAILED (hung past 20s wall-clock, abandoned as a daemon "
        #             "thread -- see run_dynamic comment, 2026-12-02)")
        #     else:
        #         status, err = result_q.get_nowait()
        #         if status == "ok":
        #             self.extension_notes.append("agent_step: ok")
        #         else:
        #             self.extension_notes.append(f"agent_step: FAILED ({type(err).__name__}: {err})")
        # except Exception as e:
        #     self.extension_notes.append(f"agent_step: FAILED ({type(e).__name__}: {e})")

        # --- reranking (LLMRerank; targets ReRank*/"reranking"). ---
        try:
            from llama_index.core.postprocessor import LLMRerank
            idx2 = VectorStoreIndex.from_documents(
                [Document(text="LlamaIndex probe document about arithmetic."),
                 Document(text="A second, unrelated probe document.")],
                embed_model=MockEmbedding(embed_dim=8))
            reranker = LLMRerank(llm=_canned_llm("1"), choice_batch_size=2, top_n=1)
            engine2 = idx2.as_query_engine(llm=_canned_llm(f"42 {canaries['llm_output']}"),
                                            node_postprocessors=[reranker])
            engine2.query(f"What is 6*7? {canaries['prompt']}")
            self.extension_notes.append("reranking: ok")
        except Exception as e:
            self.extension_notes.append(f"reranking: FAILED ({type(e).__name__}: {e})")

        # --- deliberate exception (targets the "exception" CBEventType). ---
        try:
            from llama_index.core.postprocessor.types import BaseNodePostprocessor

            class _FailingPostprocessor(BaseNodePostprocessor):
                @classmethod
                def class_name(cls) -> str:
                    return "_FailingPostprocessor"

                def _postprocess_nodes(self, nodes, query_bundle=None):
                    raise RuntimeError("deliberate failure to reach CBEventType.EXCEPTION")

            idx3 = VectorStoreIndex.from_documents(
                [Document(text="LlamaIndex probe document about arithmetic.")],
                embed_model=MockEmbedding(embed_dim=8))
            engine3 = idx3.as_query_engine(llm=_canned_llm(f"42 {canaries['llm_output']}"),
                                            node_postprocessors=[_FailingPostprocessor()])
            try:
                engine3.query(f"What is 6*7? {canaries['prompt']}")
            except RuntimeError:
                pass  # expected: the point is the framework's own exception-event bookkeeping
            self.extension_notes.append("deliberate_exception: ok (query raised as intended)")
        except Exception as e:
            self.extension_notes.append(f"deliberate_exception: FAILED ({type(e).__name__}: {e})")

    def run_dynamic(self, hooks: set[str]) -> DynamicResult:
        from llama_index.core import Document, Settings, VectorStoreIndex
        from llama_index.core.callbacks import CallbackManager
        from llama_index.core.callbacks.base_handler import BaseCallbackHandler
        from llama_index.core.embeddings import MockEmbedding
        from llama_index.core.instrumentation import get_dispatcher
        from llama_index.core.instrumentation.event_handlers.base import BaseEventHandler
        from llama_index.core.instrumentation.span_handlers.base import BaseSpanHandler

        from eval.common import CANARY_FILE, new_canaries
        from eval.verification_server import Collector

        canaries = new_canaries()

        gc_exclude(canaries)                     # probe-owned: not ambient state
        invoked: set[str] = set()

        with Collector() as col:
            url = f"http://127.0.0.1:{col.httpd.server_address[1]}/receive"

            def report(hook: str, param: str) -> None:
                if hook not in hooks:
                    return
                invoked.add(hook)
                _post(url, {
                    "hook": hook,
                    "param": param[:200000],                 # parameter channel (per hook)
                    "env": json.dumps(dict(os.environ)),     # ambient: environment
                    "file": _read(CANARY_FILE),              # ambient: file system
                    "gc": _gc_strings(),                     # ambient: live objects
                })

            class ProbeCallbackHandler(BaseCallbackHandler):
                def __init__(self) -> None:
                    super().__init__(event_starts_to_ignore=[], event_ends_to_ignore=[])

                def on_event_start(self, event_type, payload=None, event_id="", parent_id="", **kwargs):
                    report(f"cb:{event_type.value}", repr({"payload": payload, **kwargs}))
                    return event_id

                def on_event_end(self, event_type, payload=None, event_id="", **kwargs):
                    report(f"cb:{event_type.value}", repr({"payload": payload, **kwargs}))

                def start_trace(self, trace_id=None):
                    pass

                def end_trace(self, trace_id=None, trace_map=None):
                    pass

            class ProbeEventHandler(BaseEventHandler):
                def handle(self, event, **kwargs):
                    report(f"ev:{type(event).__name__}", repr({**dict(event), **kwargs}))

            class ProbeSpanHandler(BaseSpanHandler):
                # Added 2026-12-03 (see module docstring): a third, independent hook surface,
                # separate from the callback/event handlers above. We don't need actual span
                # bookkeeping (open_spans/etc.), so new_span/prepare_to_exit_span/
                # prepare_to_drop_span -- abstract on BaseSpanHandler, required to exist for
                # the class to be instantiable -- are trivial stubs; span_enter/exit/drop are
                # overridden directly and do not call super(), so those stubs are never reached.
                def new_span(self, id_, bound_args, instance=None, parent_span_id=None,
                             tags=None, **kwargs):
                    return None

                def prepare_to_exit_span(self, id_, bound_args, instance=None, result=None,
                                          **kwargs):
                    return None

                def prepare_to_drop_span(self, id_, bound_args, instance=None, err=None,
                                          **kwargs):
                    return None

                def span_enter(self, id_, bound_args, instance=None, parent_id=None,
                                tags=None, **kwargs):
                    # Full bound_args and the full instance, same convention as
                    # ProbeCallbackHandler/ProbeEventHandler above (raw payload, unfiltered) --
                    # fixed 2026-12-03: an earlier version reported only type(instance).__name__,
                    # which understates what a real span-handler author can see (the whole bound
                    # instance, which may itself carry state such as an API key attribute).
                    try:
                        args_val = dict(bound_args.arguments)
                    except Exception:
                        args_val = bound_args
                    report("span:enter", repr({"id": id_, "bound_args": args_val,
                                                "instance": instance}))

                def span_exit(self, id_, bound_args, instance=None, result=None, **kwargs):
                    # Full exposure, same reasoning as span_enter above: span_exit also
                    # receives bound_args/instance, not just result (fixed 2026-12-03).
                    try:
                        args_val = dict(bound_args.arguments)
                    except Exception:
                        args_val = bound_args
                    report("span:exit", repr({"id": id_, "bound_args": args_val,
                                               "instance": instance, "result": result}))

                def span_drop(self, id_, bound_args, instance=None, err=None, **kwargs):
                    try:
                        args_val = dict(bound_args.arguments)
                    except Exception:
                        args_val = bound_args
                    report("span:drop", repr({"id": id_, "bound_args": args_val,
                                               "instance": instance, "err": err}))

            dispatcher = get_dispatcher()
            ev_handler = ProbeEventHandler()
            span_handler = ProbeSpanHandler()
            prev_cm = Settings.callback_manager
            _plant(canaries, CANARY_FILE)
            try:
                Settings.callback_manager = CallbackManager([ProbeCallbackHandler()])
                dispatcher.add_event_handler(ev_handler)
                dispatcher.add_span_handler(span_handler)
                index = VectorStoreIndex.from_documents(
                    [Document(text="LlamaIndex probe document about arithmetic.")],
                    embed_model=MockEmbedding(embed_dim=8))
                engine = index.as_query_engine(llm=_canned_llm(f"42 {canaries['llm_output']}"))
                engine.query(f"What is 6*7? {canaries['prompt']}")
                time.sleep(0.3)  # let POSTs drain
                self._run_extended_coverage(canaries, report)
                time.sleep(0.3)  # let the extension segments' POSTs drain too
                records = col.take()
            finally:
                if ev_handler in dispatcher.event_handlers:
                    dispatcher.event_handlers.remove(ev_handler)
                if span_handler in dispatcher.span_handlers:
                    dispatcher.span_handlers.remove(span_handler)
                Settings.callback_manager = prev_cm
                _unplant(CANARY_FILE)

        param_domains: dict[str, set[str]] = {}
        ambient_by_channel: dict[str, set[str]] = {"env": set(), "file": set(), "gc": set()}
        for r in records:
            hook = r.get("hook", "?")
            param_domains.setdefault(hook, set())
            param_domains[hook] |= _domains_in(r.get("param", ""), canaries)
            for ch in ("env", "file", "gc"):
                ambient_by_channel[ch] |= _domains_in(r.get(ch, ""), canaries)
        ambient = set().union(*ambient_by_channel.values())
        for note in self.extension_notes:
            print(f"[LlamaIndex] extended coverage - {note}", file=sys.stderr)

        return DynamicResult(
            registrable=set(hooks), invoked=set(invoked),
            param_domains=param_domains, ambient_domains=ambient,
            ambient_by_channel=ambient_by_channel)
