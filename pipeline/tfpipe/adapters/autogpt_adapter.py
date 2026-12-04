"""AutoGPT adapter: Stages 1b-4 with classic forge only (synthetic proposal/result, no LLM).

At the pinned commit (b97f097, classic agpt 0.5.0) AutoGPT has no plugin hooks; the
agent-lifecycle monitoring extension points are the forge component protocols in
forge.agent.protocols (ADAPTERS_SPEC.md, section 4): AfterParse.after_parse,
AfterExecute.after_execute and ExecutionFailure.execution_failure ("proto:<method>").
DirectiveProvider / CommandProvider / MessageProvider supply prompt content and are not
monitoring hooks, so they are excluded.

Added 2026-12-03: a second, independent native hook surface was found --
forge.file_storage.base.FileSyncHandler, a watchdog.events.FileSystemEventHandler subclass
used to mirror changes made to a locally-watched workspace directory into forge's abstracted
FileStorage backend. Its four methods (on_modified/on_created/on_deleted/on_moved,
"fsync:<method>") are genuinely triggered by filesystem state changes (not agent-component
lifecycle), and on_modified/on_created read the changed file's bytes before forwarding them to
storage.write_file(), so they are a real parameter-channel pathway for file-system data, not
just metadata.

Workflow: a minimal BaseAgent subclass carrying one probe AgentComponent that implements the
three protocols; the hooks are driven through forge's own component pipeline
(BaseAgent.run_pipeline), which deep-copies the argument for each component as in a real run.
No LLM is involved: the proposal (prompt canary in the proposed command's arguments; its
raw_message mirrors that tool call and carries no model text), the ActionResult (llm_output
canary in its outputs) and the error (no canary) are synthetic. Note: at the pin, only
after_parse (Agent.propose_action) and after_execute (Agent.execute / do_not_execute) have call
sites; execution_failure is declared but never invoked by forge or original_autogpt.

Channels are split as in the other adapters: the parameter channel is the single protocol
argument the pipeline hands the component; env, file and GC-reachable objects form one
framework-wide ambient set. Session lives in memory only (forge hands hooks no request context).
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

from . import _ensure_hookguard_on_path  # noqa: F401  (side effect: sys.path)

from ..pipeline import DynamicResult
from ..snapshot import count_functions, lexical_candidates
from .crewai_adapter import _NetworkGuard
from .langchain_adapter import _domains_in, _gc_strings, _post, _read, gc_exclude
from .llamaindex_adapter import _plant, _unplant

# Monitoring protocols at the pin: protocol class -> method (ADAPTERS_SPEC.md, section 4).
_PROTOCOLS = {"AfterParse": "after_parse", "AfterExecute": "after_execute",
              "ExecutionFailure": "execution_failure"}

# forge.file_storage.base.FileSyncHandler methods (added 2026-12-03, see module docstring).
_FSYNC_METHODS = ("on_modified", "on_created", "on_deleted", "on_moved")

_CONTRACTS: dict[str, set[str]] = {
    "after_parse": {"prompt"},           # the proposed command/args
    "after_execute": {"llm_output"},     # the action result
    "execution_failure": set(),          # the error only
    "on_modified": {"device"},           # reads the changed file's bytes
    "on_created": {"device"},            # reads the new file's bytes
    "on_deleted": set(),                 # path only, no content
    "on_moved": set(),                   # src/dest paths only, no content
}


class AutoGPTAdapter:
    name = "AutoGPT"

    def functions_count(self) -> int:
        return count_functions(self.name)

    def lexical_candidates(self) -> set[str]:
        return lexical_candidates(self.name)

    def registrable_hooks(self) -> set[str]:
        """Monitoring protocol methods present in the installed forge.agent.protocols, plus
        the filesystem-sync watchdog handler (forge.file_storage.base.FileSyncHandler) -- a
        second, independent native hook surface triggered by filesystem state changes rather
        than agent-component lifecycle (added 2026-12-03, see module docstring)."""
        from forge.agent import protocols
        hooks = {f"proto:{m}" for cls, m in _PROTOCOLS.items()
                 if callable(getattr(getattr(protocols, cls, None), m, None))}
        try:
            from forge.file_storage.base import FileSyncHandler
        except ImportError:
            return hooks
        return hooks | {f"fsync:{m}" for m in _FSYNC_METHODS
                        if callable(getattr(FileSyncHandler, m, None))}

    def contract_domains(self, hook: str) -> set[str] | None:
        key = hook.partition(":")[2]
        return set(_CONTRACTS[key]) if key in _CONTRACTS else None

    def run_dynamic(self, hooks: set[str]) -> DynamicResult:
        from forge.agent import protocols
        from forge.agent.base import BaseAgent, BaseAgentSettings
        from forge.llm.providers.schema import (AssistantChatMessage, AssistantFunctionCall,
                                                AssistantToolCall)
        from forge.models.action import ActionProposal, ActionSuccessResult
        from forge.utils.exceptions import CommandExecutionError

        from eval.common import CANARY_FILE, new_canaries
        from eval.verification_server import Collector

        canaries = new_canaries()

        gc_exclude(canaries)                     # probe-owned: not ambient state
        invoked: set[str] = set()

        with Collector() as col:
            url = f"http://127.0.0.1:{col.httpd.server_address[1]}/receive"

            def report(hook: str, arg) -> None:
                if hook not in hooks:
                    return
                invoked.add(hook)
                _post(url, {
                    "hook": hook,
                    "param": repr(arg)[:200000],             # parameter channel (per hook)
                    "env": json.dumps(dict(os.environ)),     # ambient: environment
                    "file": _read(CANARY_FILE),              # ambient: file system
                    "gc": _gc_strings(),                     # ambient: live objects
                })

            class ProbeComponent(protocols.AfterParse, protocols.AfterExecute,
                                 protocols.ExecutionFailure):
                def after_parse(self, result) -> None:
                    report("proto:after_parse", result)

                def after_execute(self, result) -> None:
                    report("proto:after_execute", result)

                def execution_failure(self, error) -> None:
                    report("proto:execution_failure", error)

            class ProbeAgent(BaseAgent):
                def __init__(self, settings):
                    super().__init__(settings)
                    self.probe = ProbeComponent()   # collected by AgentMeta._collect_components

                async def propose_action(self):
                    raise NotImplementedError

                async def execute(self, proposal, user_feedback=""):
                    raise NotImplementedError

                async def do_not_execute(self, denied_proposal, user_feedback):
                    raise NotImplementedError

            call = AssistantFunctionCall(name="web_search",
                                         arguments={"query": f"What is 6*7? {canaries['prompt']}"})
            proposal = ActionProposal(
                thoughts="Search for the answer.", use_tool=call,
                raw_message=AssistantChatMessage(
                    content="", tool_calls=[AssistantToolCall(id="call-1", type="function", function=call)]))
            result = ActionSuccessResult(outputs=f"42 {canaries['llm_output']}")
            error = CommandExecutionError("web_search failed: connection reset")

            async def workflow(agent):
                await agent.run_pipeline(protocols.AfterParse.after_parse, proposal)
                await agent.run_pipeline(protocols.AfterExecute.after_execute, result)
                await agent.run_pipeline(protocols.ExecutionFailure.execution_failure, error)

            _plant(canaries, CANARY_FILE)
            try:
                with _NetworkGuard() as guard:
                    agent = ProbeAgent(BaseAgentSettings(name="probe", description="pipeline probe agent",
                                                         task="Answer an arithmetic question."))
                    asyncio.run(workflow(agent))
                    time.sleep(0.3)  # let POSTs drain

                    # --- fsync watchdog segment (added 2026-12-03, see module docstring) ---
                    fsync_note = "ok"
                    tmp_root: Path | None = None
                    observer = None
                    try:
                        from forge.file_storage.base import FileStorageConfiguration, FileSyncHandler
                        from forge.file_storage.local import LocalFileStorage
                        from watchdog.observers import Observer

                        tmp_root = Path(tempfile.mkdtemp(prefix="tf_fsync_"))
                        storage = LocalFileStorage(
                            FileStorageConfiguration(root=tmp_root, restrict_to_root=False))

                        class ProbeFileSyncHandler(FileSyncHandler):
                            def on_modified(self, event):
                                if not event.is_directory:
                                    try:
                                        content = Path(event.src_path).read_bytes()
                                    except OSError:
                                        content = b""
                                    report("fsync:on_modified",
                                           {"src_path": event.src_path, "content": content})
                                return super().on_modified(event)

                            def on_created(self, event):
                                if not event.is_directory:
                                    try:
                                        content = Path(event.src_path).read_bytes()
                                    except OSError:
                                        content = b""
                                    report("fsync:on_created",
                                           {"src_path": event.src_path, "content": content})
                                return super().on_created(event)

                            def on_deleted(self, event):
                                report("fsync:on_deleted", {"src_path": event.src_path})
                                return super().on_deleted(event)

                            def on_moved(self, event):
                                report("fsync:on_moved",
                                       {"src_path": event.src_path, "dest_path": event.dest_path})
                                return super().on_moved(event)

                        handler = ProbeFileSyncHandler(storage, path=tmp_root)
                        observer = Observer()
                        observer.schedule(handler, str(tmp_root), recursive=False)
                        observer.start()
                        time.sleep(0.3)  # let the watcher thread spin up before the first write

                        # Fixed 2026-12-03: the probe file's content must carry the "device"
                        # canary (this is a file-content channel -- on_modified/on_created's
                        # contract is {"device"}, matching _plant()'s convention elsewhere of
                        # writing c["device"] to CANARY_FILE), not "llm_output". The original
                        # version wrote llm_output here, which made on_created look
                        # over-privileged for a reason that was just a probe bug, not a real
                        # AutoGPT finding.
                        probe_file = tmp_root / "probe.txt"
                        probe_file.write_text(f"42 {canaries['device']}")   # -> on_created
                        time.sleep(0.8)
                        probe_file.write_text(f"43 {canaries['device']}")   # -> on_modified
                        time.sleep(0.8)
                        moved_file = tmp_root / "probe_moved.txt"
                        probe_file.rename(moved_file)                      # -> on_moved
                        time.sleep(0.8)
                        moved_file.unlink()                                # -> on_deleted
                        time.sleep(0.8)

                        fired = {h for h in invoked if h.startswith("fsync:")}
                        missing = {f"fsync:{m}" for m in _FSYNC_METHODS} - fired
                        if missing:
                            fsync_note = f"ok (no event observed for: {sorted(missing)})"
                    except Exception as e:
                        fsync_note = f"FAILED ({type(e).__name__}: {e})"
                    finally:
                        if observer is not None:
                            with contextlib.suppress(Exception):
                                observer.stop()
                                observer.join(timeout=5)
                        if tmp_root is not None:
                            with contextlib.suppress(Exception):
                                shutil.rmtree(tmp_root, ignore_errors=True)
                    print(f"[AutoGPT] fsync watchdog segment - {fsync_note}", file=sys.stderr)
                records = col.take()
            finally:
                _unplant(CANARY_FILE)
        if guard.attempts:
            print(f"[AutoGPT] non-loopback network attempts refused: {guard.attempts[:5]}")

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
