"""Turn LangChain callback arguments into JSON (mediator side) and back (worker side).

Projection keeps only what the contract grants. Only plain data crosses the
process boundary, so the hook can never reach the original objects (G3).
"""
from __future__ import annotations

import json
from typing import Any
from uuid import UUID

from .contracts import (ALWAYS_ALLOWED_KWARGS, INVOCATION_PARAMS_ALLOWLIST, INVOCATION_PARAMS_HOOKS,
                        INVOCATION_PARAMS_INT_ONLY, POSITIONAL, RETRY_STATE_FIELDS, RETRY_STATE_HOOKS,
                        TOKEN_USAGE_HOOKS, TOKEN_USAGE_KEYS, granted_params)

_MAX_DEPTH = 6


def _plain(v: Any, depth: int = 0) -> Any:
    """Best-effort conversion of a value to JSON-safe plain data."""
    if depth > _MAX_DEPTH:
        return "<truncated>"
    if v is None or isinstance(v, (bool, int, float, str)):
        return v
    if isinstance(v, UUID):
        return str(v)
    if isinstance(v, dict):
        return {str(k): _plain(x, depth + 1) for k, x in v.items()}
    if isinstance(v, (list, tuple, set)):
        return [_plain(x, depth + 1) for x in v]
    # LangChain messages / documents / generations: keep their text only
    for attr in ("content", "page_content", "text"):
        if hasattr(v, attr) and isinstance(getattr(v, attr), (str, list)):
            return _plain(getattr(v, attr), depth + 1)
    return f"<{type(v).__name__}>"


def _project_value(param: str, value: Any) -> Any:
    if param == "messages":  # list[list[BaseMessage]]
        return [[{"type": getattr(m, "type", "human"), "content": _plain(getattr(m, "content", ""))}
                 for m in batch] for batch in value]
    if param == "response":  # LLMResult
        gens = getattr(value, "generations", []) or []
        return {"generations": [[{"text": getattr(g, "text", "")} for g in batch] for batch in gens]}
    if param == "action":  # AgentAction
        return {"tool": getattr(value, "tool", ""), "tool_input": _plain(getattr(value, "tool_input", "")),
                "log": getattr(value, "log", "")}
    if param == "finish":  # AgentFinish
        return {"return_values": _plain(getattr(value, "return_values", {})), "log": getattr(value, "log", "")}
    if param == "documents":
        return [{"page_content": getattr(d, "page_content", "")} for d in value]  # metadata dropped
    if param == "error":
        return {"type": type(value).__name__}  # message dropped: may echo secrets
    return _plain(value)


def _scalar(v: Any) -> bool:
    return v is None or isinstance(v, (bool, int, float, str))


def _count(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _allowlisted_invocation_params(params: Any) -> tuple[dict, list[str]]:
    """Benign scalar model configuration only (contracts.INVOCATION_PARAMS_ALLOWLIST)."""
    if not isinstance(params, dict):
        return {}, ["invocation_params"]
    out, dropped = {}, []
    for k, v in params.items():
        if k in INVOCATION_PARAMS_INT_ONLY:
            ok = _count(v)
        else:
            ok = k in INVOCATION_PARAMS_ALLOWLIST and (
                _scalar(v) or (k == "stop" and isinstance(v, (list, tuple)) and all(isinstance(x, str) for x in v)))
        if ok:
            out[k] = list(v) if isinstance(v, tuple) else v
        else:
            dropped.append(f"invocation_params.{k}")
    return out, dropped


def _token_counts(usage: Any) -> dict:
    """Plain-int token counts under contracts.TOKEN_USAGE_KEYS; everything else is dropped."""
    if hasattr(usage, "model_dump"):
        usage = usage.model_dump()
    if not isinstance(usage, dict):
        return {}
    return {k: usage[k] for k in TOKEN_USAGE_KEYS if _count(usage.get(k))}


def _add_token_usage(projected: dict, response: Any) -> None:
    """Attach token-usage counts of an LLMResult to its projected form (on_llm_end only)."""
    usage = _token_counts((getattr(response, "llm_output", None) or {}).get("token_usage"))
    if usage:
        projected["llm_output"] = {"token_usage": usage}
    for pbatch, batch in zip(projected["generations"], getattr(response, "generations", []) or []):
        for pg, g in zip(pbatch, batch):
            usage = _token_counts(getattr(getattr(g, "message", None), "usage_metadata", None))
            if usage:
                pg["usage_metadata"] = usage


def _retry_counters(retry_state: Any) -> dict:
    """The allowlisted numeric counters of a tenacity RetryCallState (contracts.RETRY_STATE_FIELDS)."""
    out = {}
    for f in RETRY_STATE_FIELDS:
        try:
            v = getattr(retry_state, f)
        except Exception:
            continue
        if v is None or (isinstance(v, (int, float)) and not isinstance(v, bool)):
            out[f] = v
    return out


def project(hook: str, args: tuple, kwargs: dict, requested: set[str] | None = None) -> tuple[dict, list[str]]:
    """Return (projected_payload, dropped_param_names)."""
    bound = dict(zip(POSITIONAL.get(hook, ()), args))
    bound.update(kwargs)
    grant = granted_params(hook, requested)
    out: dict[str, Any] = {}
    dropped: list[str] = []
    for k, v in bound.items():
        if k in grant:
            out[k] = _project_value(k, v)
            if k == "response" and hook in TOKEN_USAGE_HOOKS:
                _add_token_usage(out[k], v)
        elif k in ALWAYS_ALLOWED_KWARGS:
            out[k] = _plain(v)
        elif k == "retry_state" and hook in RETRY_STATE_HOOKS:
            out[k] = _retry_counters(v)
        elif k == "invocation_params" and hook in INVOCATION_PARAMS_HOOKS:
            out[k], dropped_keys = _allowlisted_invocation_params(v)
            dropped += dropped_keys
        else:
            dropped.append(k)
    return out, dropped


def dumps(event: dict) -> str:
    return json.dumps(event, ensure_ascii=False, separators=(",", ":"))


# ---------------------------------------------------------------- worker side
class RetryStateStandIn:
    """Worker-side stand-in for tenacity's RetryCallState: the forwarded counters only.

    `outcome` is a constant None (tracers test it; LangChain's records `outcome: "N/A"`): it is
    never forwarded, so the call's result / exception cannot reach the hook through it."""
    __slots__ = RETRY_STATE_FIELDS + ("outcome",)

    def __init__(self, attempt_number=None, idle_for=None, seconds_since_start=None):
        self.attempt_number, self.idle_for, self.seconds_since_start = attempt_number, idle_for, seconds_since_start
        self.outcome = None

    def __repr__(self) -> str:
        return (f"RetryStateStandIn(attempt_number={self.attempt_number!r}, idle_for={self.idle_for!r}, "
                f"seconds_since_start={self.seconds_since_start!r})")


def rehydrate(hook: str, payload: dict) -> tuple[tuple, dict]:
    """Rebuild the call signature a BaseCallbackHandler expects, from projected data."""
    from langchain_core.agents import AgentAction, AgentFinish
    from langchain_core.documents import Document
    from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
    from langchain_core.outputs import ChatGeneration, Generation, LLMResult

    p = dict(payload)
    for k in ("run_id", "parent_run_id"):
        if p.get(k):
            p[k] = UUID(p[k])
    msg_cls = {"human": HumanMessage, "ai": AIMessage, "system": SystemMessage}

    if "messages" in p:
        p["messages"] = [[msg_cls.get(m["type"], HumanMessage)(content=m["content"]) if m["type"] != "tool"
                          else ToolMessage(content=m["content"], tool_call_id="redacted")
                          for m in batch] for batch in p["messages"]]
    if "response" in p:
        def generation(g: dict) -> Generation:
            # Token counts of a chat generation travel on its message (AIMessage.usage_metadata,
            # which requires input/output/total tokens); otherwise a plain text Generation.
            um = g.get("usage_metadata") or {}
            if {"input_tokens", "output_tokens", "total_tokens"} <= um.keys():
                return ChatGeneration(message=AIMessage(content=g["text"], usage_metadata=um))
            return Generation(text=g["text"])
        p["response"] = LLMResult(generations=[[generation(g) for g in b] for b in p["response"]["generations"]],
                                  llm_output=p["response"].get("llm_output"))
    if "action" in p:
        p["action"] = AgentAction(**p["action"])
    if "finish" in p:
        p["finish"] = AgentFinish(**p["finish"])
    if "documents" in p:
        p["documents"] = [Document(page_content=d["page_content"]) for d in p["documents"]]
    if isinstance(p.get("retry_state"), dict):
        p["retry_state"] = RetryStateStandIn(**{f: p["retry_state"].get(f) for f in RETRY_STATE_FIELDS})
    if "error" in p:
        p["error"] = RuntimeError(f"redacted {p['error'].get('type', 'Error')}")

    # Positional parameters the handler expects but was not granted get an empty value,
    # so handler signatures still bind (e.g. `serialized` -> {}).
    empty = {"serialized": {}, "prompts": [], "messages": [[]], "inputs": {}, "outputs": {},
             "input_str": "", "output": "", "query": "", "documents": [], "text": "", "token": "",
             "retry_state": None, "data": None, "event": None, "name": ""}
    args = []
    for name in POSITIONAL.get(hook, ()):
        args.append(p.pop(name, empty.get(name)))
    return tuple(args), p
