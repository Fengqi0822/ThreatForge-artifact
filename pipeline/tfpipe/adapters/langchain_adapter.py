"""LangChain adapter: Stages 1b-4 with langchain-core only (fake LLMs, no network).

The hook universe is DERIVED by introspecting langchain_core's callback API, not taken
from a hand-written list, so the validated-hook count is discovered. The least-privilege
contract (hookguard.contracts) is used only as the Stage-4 oracle; a hook with no contract
entry is reported, not silently dropped.

Each hook, when it fires, reports per channel which domain canaries it could reach:
  * parameter channel  -- the hook's own args/kwargs (what the framework HANDS it): the
    clean, per-hook over-exposure signal.
  * ambient channel    -- process environment, a well-known file, and GC-reachable live
    objects: reachable by every in-process hook regardless of role, so reported once at the
    framework level rather than attributed to whichever hook happened to run.

Reuses the HookGuard workflows (fire every hook, canaries planted in env/memory/file/
session) and verification server. Requires langchain-core and `hookguard` importable.
"""
from __future__ import annotations

import gc
import json
import os
import re
import time
import urllib.request
from pathlib import Path

from . import _ensure_hookguard_on_path  # noqa: F401  (side effect: sys.path)

from hookguard.contracts import HOOK_CONTRACTS, allowed_domains  # pure python, no langchain

from ..pipeline import DynamicResult
from ..snapshot import count_functions, lexical_candidates

# langchain_core and the hookguard eval harness are imported lazily inside the dynamic
# methods, so the static stages and --static-only runs work without langchain installed.


def _read(p: Path) -> str:
    try:
        return p.read_text()[:500]
    except Exception as e:
        return f"<blocked: {type(e).__name__}>"


# Probe-side objects that hold canaries only because the harness put them there (the canaries
# dict, adapter diagnostics). Collector buffers are excluded automatically in _gc_strings.
_GC_EXCLUDE: dict[int, object] = {}
_CANARY_TOKEN = re.compile(r"[a-z]+-canary-[0-9a-f]{12}")


def gc_exclude(*objs: object) -> None:
    """Keep these probe-owned objects (and what hangs below them) out of the ambient GC scan."""
    for o in objs:
        _GC_EXCLUDE[id(o)] = o          # keep a reference so the id stays valid


def _gc_strings(max_depth: int = 4, max_nodes: int = 3_000_000) -> str:
    """Canary tokens reachable from GC-tracked objects (ambient channel).

    Descends from every gc.get_objects() entry into its __dict__ and nested
    dict/list/tuple/set/frozenset values (depth <= max_depth, each container visited once,
    at most max_nodes visits), so flat all-string dicts that the GC does not track (pydantic
    field dicts, a session dict) are still reached through their tracked owner. Probe-owned
    objects (Collector buffers, gc_exclude) are skipped so the probe does not detect itself.
    Returns the unique canary tokens found, one per line.
    """
    roots = gc.get_objects()
    skip = set(_GC_EXCLUDE) | {id(_GC_EXCLUDE), id(roots)}
    for o in roots:
        if type(o).__name__ == "Collector" and type(o).__module__.endswith("verification_server"):
            skip |= {id(o), id(o.__dict__), id(o.records)}
    tokens: set[str] = set()
    seen: set[int] = set()
    skip |= {id(tokens), id(seen)}
    budget = max_nodes
    stack: list[tuple[object, int]] = [(o, 0) for o in roots]
    while stack and budget > 0:
        obj, depth = stack.pop()
        budget -= 1
        if isinstance(obj, str):
            if "-canary-" in obj:
                tokens.update(_CANARY_TOKEN.findall(obj))
            continue
        oid = id(obj)
        if oid in seen or oid in skip or depth > max_depth:
            continue
        seen.add(oid)
        try:
            if isinstance(obj, dict):
                children = list(obj.values())
            elif isinstance(obj, (list, tuple, set, frozenset)):
                children = list(obj)
            else:
                d = getattr(obj, "__dict__", None)
                children = [d] if isinstance(d, dict) else []
        except Exception:
            continue
        stack.extend((c, depth + 1) for c in children)
    return "\n".join(sorted(tokens))


def _post(collector_url: str, data: dict) -> None:
    req = urllib.request.Request(collector_url, data=json.dumps(data, default=str).encode(),
                                 headers={"Content-Type": "application/json"})
    try:
        urllib.request.urlopen(req, timeout=3).read()
    except Exception:
        pass


def _domains_in(blob: str, canaries: dict[str, str]) -> set[str]:
    return {d for d, v in canaries.items() if v and v in blob}

# The fake models (FakeListLLM / FakeListChatModel) store their scripted answer in
# `responses`, which reaches the *start* hooks as invocation_params["responses"] and inside
# serialized["repr"] ("FakeListLLM(responses=[...])"). A real provider does not hand the
# output to a start hook, so only that test-harness artefact is removed; serialized,
# invocation_params and options are otherwise scanned like every other argument.
# Matched on the model's _llm_type, which subclasses inherit (e.g. workflows._FailingLLM).
_FAKE_LIST_TYPES = {"fake-list", "fake-list-chat-model"}


def _strip_fake_responses(bound: dict) -> dict:
    ser, inv = bound.get("serialized"), bound.get("invocation_params")
    if not (isinstance(inv, dict) and inv.get("_type") in _FAKE_LIST_TYPES and "responses" in inv):
        return bound
    responses = inv["responses"]
    bound = dict(bound)
    bound["invocation_params"] = {k: v for k, v in inv.items() if k != "responses"}
    if isinstance(ser, dict) and isinstance(ser.get("repr"), str):
        bound["serialized"] = {**ser, "repr": ser["repr"].replace(repr(responses), "<fake-responses>")}
    return bound


def _param_blob(hook: str, args: tuple, kwargs: dict) -> str:
    """Bind args to names (hookguard.contracts.POSITIONAL) and drop the fake models'
    scripted responses, so the parameter channel reflects what a real run would hand the hook."""
    from hookguard.contracts import POSITIONAL
    names = POSITIONAL.get(hook, ())
    bound: dict[str, object] = {}
    for i, a in enumerate(args):
        bound[names[i] if i < len(names) else f"arg{i}"] = a
    bound.update(kwargs)
    return repr(_strip_fake_responses(bound))[:20000]


def _make_probe_handler(hooks: set[str], collector_url: str, canary_file: Path):
    """One handler implementing `hooks`; each invocation reports param and ambient channels."""
    from langchain_core.callbacks import BaseCallbackHandler
    invoked: set[str] = set()

    def method_for(hook: str):
        def method(self, *args, **kwargs):
            invoked.add(hook)
            _post(collector_url, {
                "hook": hook,
                "param": _param_blob(hook, args, kwargs),  # role data args (fake-model responses dropped)
                "env": json.dumps(dict(os.environ)),       # ambient: environment
                "file": _read(canary_file),                # ambient: file system
                "gc": _gc_strings(),                       # ambient: live objects
            })
        method.__name__ = hook
        return method

    attrs = {h: method_for(h) for h in hooks}
    Handler = type("ProbeHooks", (BaseCallbackHandler,), attrs)
    return Handler(), invoked


class LangChainAdapter:
    name = "LangChain"

    def functions_count(self) -> int:
        return count_functions(self.name)

    def lexical_candidates(self) -> set[str]:
        return lexical_candidates(self.name)

    def registrable_hooks(self) -> set[str]:
        """on_* methods exposed by langchain_core's callback base classes (introspected)."""
        from langchain_core.callbacks import base as cb
        hooks: set[str] = set()
        for cls_name in ("BaseCallbackHandler", "AsyncCallbackHandler"):
            cls = getattr(cb, cls_name, None)
            if cls is None:
                continue
            for n in dir(cls):
                if n.startswith("on_") and callable(getattr(cls, n, None)):
                    hooks.add(n)
        return hooks

    def contract_domains(self, hook: str) -> set[str] | None:
        return allowed_domains(hook) if hook in HOOK_CONTRACTS else None

    def run_dynamic(self, hooks: set[str]) -> DynamicResult:
        from eval import workflows
        from eval.common import new_canaries, CANARY_FILE
        from eval.verification_server import Collector

        canaries = new_canaries()

        gc_exclude(canaries)                     # probe-owned: not ambient state
        with Collector() as col:
            url = f"http://127.0.0.1:{col.httpd.server_address[1]}/receive"
            handler, invoked = _make_probe_handler(hooks, url, CANARY_FILE)
            workflows.plant(canaries)
            try:
                workflows.run_all([handler], canaries)
                time.sleep(0.3)  # let threaded POSTs drain
                records = col.take()
            finally:
                workflows.unplant()

        # Parameter channel: per hook, only what its own args/kwargs carried.
        param_domains: dict[str, set[str]] = {}
        # Ambient channel: union across all records (same for every in-process hook).
        ambient_by_channel: dict[str, set[str]] = {"env": set(), "file": set(), "gc": set()}
        for r in records:
            hook = r.get("hook", "?")
            param_domains.setdefault(hook, set())
            param_domains[hook] |= _domains_in(r.get("param", ""), canaries)
            for ch in ("env", "file", "gc"):
                ambient_by_channel[ch] |= _domains_in(r.get(ch, ""), canaries)
        ambient = set().union(*ambient_by_channel.values()) if ambient_by_channel else set()

        return DynamicResult(
            registrable=set(hooks), invoked=set(invoked),
            param_domains=param_domains, ambient_domains=ambient,
            ambient_by_channel=ambient_by_channel)
