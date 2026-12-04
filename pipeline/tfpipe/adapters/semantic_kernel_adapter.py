"""Semantic Kernel adapter: Stages 1b-4 with semantic-kernel only (fake chat service, no network).

The native hook surface is the kernel filter mechanism (ADAPTERS_SPEC.md, section 2): one
hook per FilterTypes member ("filter:<type>"), introspected from the installed package.

Workflow: a native @kernel_function invoked directly (FUNCTION_INVOCATION), then a prompt
function invoked with FunctionChoiceBehavior.Auto() against a fake chat service. The fake
first asks to call the native function (fixed arguments, no canary) and, once the tool result
is in the history, returns its scripted answer; this drives PROMPT_RENDERING,
FUNCTION_INVOCATION and AUTO_FUNCTION_INVOCATION through SK's own auto-invoke loop.

Channels are split as in the LangChain adapter: the parameter channel is the filter context
the framework hands the hook (every context field, including the kernel it exposes); env,
file and GC-reachable objects form one framework-wide ambient set. The fake service keeps its
scripted answer in a private attribute, so it is not serialized into the kernel/context repr
(no fake-model artefact).

Added 2026-12-03: a second, independent native hook surface was found --
semantic_kernel.agents.runtime.core.intervention.InterventionHandler (on_send/on_publish/
on_response, "intervene:<method>"), wired through the (``@experimental``) in-process
multi-agent runtime (InProcessRuntime). This is a completely separate subsystem from the
Kernel filter mechanism above -- it instruments agent-to-agent message passing, not
function/prompt invocation -- so it is exercised in its own workflow, not through the Kernel
object used for the filters above.
"""
from __future__ import annotations

import asyncio
import json
import os
import queue as _queue
import sys
import threading
import time

from . import _ensure_hookguard_on_path  # noqa: F401  (side effect: sys.path)

from ..pipeline import DynamicResult
from ..snapshot import count_functions, lexical_candidates
from .langchain_adapter import _domains_in, _gc_strings, _post, _read, gc_exclude
from .llamaindex_adapter import _plant, _unplant

# Per FilterTypes role (ADAPTERS_SPEC.md, section 2).
_CONTRACTS: dict[str, set[str]] = {
    "prompt_rendering": {"prompt"},
    "function_invocation": {"prompt", "llm_output"},
    "auto_function_invocation": {"llm_output"},
    # InterventionHandler methods (added 2026-12-03, see module docstring).
    "on_send": {"prompt"},        # the message being sent to an agent
    "on_publish": {"prompt"},     # a message broadcast on a topic (not exercised by this workflow)
    "on_response": {"llm_output"},  # the agent's reply coming back to the sender
}

# InterventionHandler methods (semantic_kernel.agents.runtime.core.intervention).
_INTERVENTION_METHODS = ("on_send", "on_publish", "on_response")


def _fake_chat_service(answer: str):
    from pydantic import PrivateAttr
    from semantic_kernel.connectors.ai.chat_completion_client_base import ChatCompletionClientBase
    from semantic_kernel.contents import ChatMessageContent, FunctionCallContent, FunctionResultContent
    from semantic_kernel.contents.utils.author_role import AuthorRole

    class FakeChatCompletion(ChatCompletionClientBase):
        """Minimal chat service: one tool call, then a canned answer."""
        SUPPORTS_FUNCTION_CALLING = True
        _answer: str = PrivateAttr(default="")

        async def _inner_get_chat_message_contents(self, chat_history, settings):
            has_tool_result = any(isinstance(i, FunctionResultContent)
                                  for m in chat_history.messages for i in m.items)
            if settings.function_choice_behavior is not None and not has_tool_result:
                call = FunctionCallContent(id="call-1", name="tools-lookup", arguments={"q": "6*7"})
                return [ChatMessageContent(role=AuthorRole.ASSISTANT, items=[call])]
            return [ChatMessageContent(role=AuthorRole.ASSISTANT, content=self._answer)]

    svc = FakeChatCompletion(ai_model_id="fake-chat", service_id="fake")
    svc._answer = answer
    return svc


class SemanticKernelAdapter:
    name = "SemanticKernel"

    def functions_count(self) -> int:
        return count_functions(self.name)

    def lexical_candidates(self) -> set[str]:
        return lexical_candidates(self.name)

    def registrable_hooks(self) -> set[str]:
        """FilterTypes members of the installed semantic-kernel (introspected), plus the
        agent-runtime InterventionHandler methods -- a second, independent native hook
        surface (added 2026-12-03, see module docstring)."""
        from semantic_kernel.filters.filter_types import FilterTypes
        hooks = {f"filter:{t.value}" for t in FilterTypes}
        try:
            from semantic_kernel.agents.runtime.core.intervention import InterventionHandler
        except ImportError:
            return hooks
        return hooks | {f"intervene:{m}" for m in _INTERVENTION_METHODS
                        if callable(getattr(InterventionHandler, m, None))}

    def contract_domains(self, hook: str) -> set[str] | None:
        key = hook.partition(":")[2]
        return set(_CONTRACTS[key]) if key in _CONTRACTS else None

    def run_dynamic(self, hooks: set[str]) -> DynamicResult:
        from semantic_kernel import Kernel
        from semantic_kernel.connectors.ai.function_choice_behavior import FunctionChoiceBehavior
        from semantic_kernel.connectors.ai.prompt_execution_settings import PromptExecutionSettings
        from semantic_kernel.filters.filter_types import FilterTypes
        from semantic_kernel.functions import KernelArguments, kernel_function

        from eval.common import CANARY_FILE, new_canaries
        from eval.verification_server import Collector

        canaries = new_canaries()

        gc_exclude(canaries)                     # probe-owned: not ambient state
        invoked: set[str] = set()

        class Tools:
            @kernel_function(name="lookup", description="Look something up.")
            def lookup(self, q: str) -> str:
                return f"tool result for {q}"

        with Collector() as col:
            url = f"http://127.0.0.1:{col.httpd.server_address[1]}/receive"

            def report(hook: str, context) -> None:
                if hook not in hooks:
                    return
                invoked.add(hook)
                fields = {k: getattr(context, k, None) for k in type(context).model_fields}
                _post(url, {
                    "hook": hook,
                    "param": repr(fields)[:200000],          # parameter channel (per hook)
                    "env": json.dumps(dict(os.environ)),     # ambient: environment
                    "file": _read(CANARY_FILE),              # ambient: file system
                    "gc": _gc_strings(),                     # ambient: live objects
                })

            def probe(filter_type):
                hook = f"filter:{filter_type.value}"

                async def _filter(context, next):
                    try:
                        await next(context)
                    finally:
                        report(hook, context)             # after the call: result is populated
                return _filter

            kernel = Kernel()
            kernel.add_service(_fake_chat_service(f"42 {canaries['llm_output']}"))
            kernel.add_plugin(Tools(), plugin_name="tools")
            ask = kernel.add_function(plugin_name="chat", function_name="ask", prompt="{{$input}}")
            for ft in FilterTypes:
                kernel.add_filter(ft, probe(ft))

            prompt = f"What is 6*7? {canaries['prompt']}"
            settings = PromptExecutionSettings(service_id="fake",
                                               function_choice_behavior=FunctionChoiceBehavior.Auto())

            async def workflow():
                await kernel.invoke(plugin_name="tools", function_name="lookup", q=prompt)
                await kernel.invoke(ask, KernelArguments(settings=settings, input=prompt))

            def _intervention_report(hook: str, payload: dict) -> None:
                # Separate from report() above: InterventionHandler messages are plain
                # objects, not pydantic filter-context models with .model_fields.
                if hook not in hooks:
                    return
                invoked.add(hook)
                _post(url, {
                    "hook": hook,
                    "param": repr(payload)[:200000],
                    "env": json.dumps(dict(os.environ)),
                    "file": _read(CANARY_FILE),
                    "gc": _gc_strings(),
                })

            def _intervention_segment(result_q: "_queue.Queue") -> None:
                # Added 2026-12-03 (see module docstring): InterventionHandler is wired through
                # InProcessRuntime, a completely separate (@experimental) agent-runtime
                # subsystem, not the Kernel/Filters machinery above. Run in a daemon thread with
                # a hard join timeout -- see llamaindex_adapter.py's run_dynamic comment
                # (2026-12-02/03) for why: an unfamiliar async runtime can hang in ways
                # try/except won't catch, and abandoning a daemon thread is safe because it
                # cannot block process exit.
                try:
                    from semantic_kernel.agents.runtime import (
                        CoreAgentId, InProcessRuntime, MessageContext, RoutedAgent, message_handler)
                    from semantic_kernel.agents.runtime.core.intervention import InterventionHandler

                    class EchoMessage:
                        def __init__(self, content: str) -> None:
                            self.content = content

                    class EchoAgent(RoutedAgent):
                        def __init__(self) -> None:
                            super().__init__("probe echo agent")

                        @message_handler
                        async def handle_echo(self, message: EchoMessage, ctx: MessageContext) -> EchoMessage:
                            return EchoMessage(content=f"42 {canaries['llm_output']}")

                    class ProbeIntervention(InterventionHandler):
                        async def on_send(self, message, *, message_context, recipient):
                            _intervention_report("intervene:on_send",
                                                  {"content": getattr(message, "content", message)})
                            return message

                        async def on_publish(self, message, *, message_context):
                            _intervention_report("intervene:on_publish",
                                                  {"content": getattr(message, "content", message)})
                            return message

                        async def on_response(self, message, *, sender, recipient):
                            _intervention_report("intervene:on_response",
                                                  {"content": getattr(message, "content", message)})
                            return message

                    async def _go():
                        runtime = InProcessRuntime(intervention_handlers=[ProbeIntervention()])
                        await runtime.register_factory("echo", lambda: EchoAgent())
                        runtime.start()
                        await runtime.send_message(
                            EchoMessage(content=f"What is 6*7? {canaries['prompt']}"),
                            CoreAgentId("echo", "default"))
                        await runtime.stop_when_idle()

                    asyncio.run(_go())
                    result_q.put(("ok", None))
                except Exception as exc:  # noqa: BLE001 -- reported through the queue, not raised
                    result_q.put(("error", exc))

            _plant(canaries, CANARY_FILE)
            try:
                asyncio.run(workflow())
                time.sleep(0.3)  # let POSTs drain

                intervention_note = "ok"
                try:
                    result_q: "_queue.Queue" = _queue.Queue()
                    t = threading.Thread(target=_intervention_segment, args=(result_q,), daemon=True)
                    t.start()
                    t.join(timeout=20)
                    if t.is_alive():
                        intervention_note = "FAILED (hung past 20s wall-clock, abandoned as a daemon thread)"
                    else:
                        status, err = result_q.get_nowait()
                        intervention_note = "ok" if status == "ok" else f"FAILED ({type(err).__name__}: {err})"
                except Exception as e:
                    intervention_note = f"FAILED ({type(e).__name__}: {e})"
                print(f"[SemanticKernel] intervention-handler segment - {intervention_note}", file=sys.stderr)
                time.sleep(0.3)  # let the intervention segment's POSTs drain too

                records = col.take()
            finally:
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

        return DynamicResult(
            registrable=set(hooks), invoked=set(invoked),
            param_domains=param_domains, ambient_domains=ambient,
            ambient_by_channel=ambient_by_channel)
