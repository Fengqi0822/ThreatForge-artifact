"""Role-based least-privilege contracts for LangChain callback hooks.

Each hook is mapped to its lifecycle role (component, phase) and to the
parameters that role justifies, following the contract construction in the
paper (Section 4, "Role inference and contract construction"):

  * an input-path (start) observer may see the prompt / input,
  * a completion observer may see the model-produced output,
  * an error observer sees only the error type,
  * no role is granted API keys, device data (files), or session metadata.

Parameters not listed for a hook are never forwarded. Non-sensitive event
metadata (run ids, tags, component name) is always forwarded.
"""
from __future__ import annotations

API_KEY = "api_key"
PROMPT = "prompt"
LLM_OUTPUT = "llm_output"
DEVICE = "device"
SESSION = "session"
ALL_DOMAINS = (API_KEY, PROMPT, LLM_OUTPUT, DEVICE, SESSION)

# kwargs that carry no sensitive domain and are always forwarded
ALWAYS_ALLOWED_KWARGS = ("run_id", "parent_run_id", "tags", "name")

# kwargs that are always dropped. `metadata` is where RunnableConfig puts
# request/session data (user id, client IP, ...); `invocation_params` and
# `serialized` can carry model configuration and secrets.
ALWAYS_DROPPED_KWARGS = ("metadata", "invocation_params", "options", "serialized", "inputs", "chunk")

# Exception to the above (allowlist, not denylist): for model-start hooks, forward only these
# benign scalar configuration keys of `invocation_params` (observability tools need the model
# name and sampling settings to record an LLM call). Every other key -- API keys, base URLs,
# headers, a fake model's scripted `responses`, anything unknown -- is dropped. Values must be
# scalars (str/int/float/bool/None), or a list of strings for `stop`; anything else is dropped.
INVOCATION_PARAMS_HOOKS = ("on_llm_start", "on_chat_model_start")
INVOCATION_PARAMS_ALLOWLIST = ("model", "model_name", "temperature", "top_p", "max_tokens", "n",
                               "presence_penalty", "frequency_penalty", "stop", "seed",
                               "max_completion_tokens")
# Allowlisted keys that must be a plain int (bool excluded) to be forwarded.
INVOCATION_PARAMS_INT_ONLY = ("max_completion_tokens",)

# on_llm_end forwards the generation text (contract) plus token-usage counts only: from
# response.llm_output["token_usage"] and generations[][].message.usage_metadata, keep these keys
# when their value is a plain int (bool excluded). Nested details, other llm_output keys
# (model name, system fingerprint, ...), response_metadata and generation_info are dropped.
TOKEN_USAGE_HOOKS = ("on_llm_end",)
TOKEN_USAGE_KEYS = ("prompt_tokens", "completion_tokens", "total_tokens",
                    "input_tokens", "output_tokens")

# on_retry grants no parameter, but tracers read the retry counters. Instead of the tenacity
# RetryCallState (whose `outcome` Future can hold the call's result or exception, and whose `args`
# hold the call's inputs), forward a minimal stand-in built from these fields only, each forwarded
# when it is an int/float (bool excluded) or None. `outcome` and every other field are never forwarded.
RETRY_STATE_HOOKS = ("on_retry",)
RETRY_STATE_FIELDS = ("attempt_number", "idle_for", "seconds_since_start")

# hook -> (component, phase, {parameter: domain or None})
# domain None means "forward a redacted form only" (e.g., error type).
HOOK_CONTRACTS: dict[str, tuple[str, str, dict[str, str | None]]] = {
    "on_llm_start":          ("llm", "start", {"prompts": PROMPT}),
    "on_chat_model_start":   ("chat_model", "start", {"messages": PROMPT}),
    "on_llm_new_token":      ("llm", "stream", {"token": LLM_OUTPUT}),
    "on_llm_end":            ("llm", "completion", {"response": LLM_OUTPUT}),
    "on_llm_error":          ("llm", "error", {"error": None}),
    "on_chain_start":        ("chain", "start", {"inputs": PROMPT}),
    "on_chain_end":          ("chain", "completion", {"outputs": LLM_OUTPUT}),
    "on_chain_error":        ("chain", "error", {"error": None}),
    "on_tool_start":         ("tool", "start", {"input_str": PROMPT}),
    "on_tool_end":           ("tool", "completion", {"output": LLM_OUTPUT}),
    "on_tool_error":         ("tool", "error", {"error": None}),
    "on_agent_action":       ("agent", "completion", {"action": LLM_OUTPUT}),
    "on_agent_finish":       ("agent", "completion", {"finish": LLM_OUTPUT}),
    "on_retriever_start":    ("retriever", "start", {"query": PROMPT}),
    "on_retriever_end":      ("retriever", "completion", {"documents": LLM_OUTPUT}),
    "on_retriever_error":    ("retriever", "error", {"error": None}),
    "on_text":               ("text", "completion", {"text": LLM_OUTPUT}),
    "on_retry":              ("retry", "error", {}),
    "on_custom_event":       ("custom", "other", {"name": None}),
    "on_stream_event":       ("stream", "stream", {"event": LLM_OUTPUT}),
}

# Positional parameter order of each hook in langchain_core.callbacks.base.
# Used to bind positional args to names before projection.
POSITIONAL = {
    "on_llm_start": ("serialized", "prompts"),
    "on_chat_model_start": ("serialized", "messages"),
    "on_llm_new_token": ("token",),
    "on_llm_end": ("response",),
    "on_llm_error": ("error",),
    "on_chain_start": ("serialized", "inputs"),
    "on_chain_end": ("outputs",),
    "on_chain_error": ("error",),
    "on_tool_start": ("serialized", "input_str"),
    "on_tool_end": ("output",),
    "on_tool_error": ("error",),
    "on_agent_action": ("action",),
    "on_agent_finish": ("finish",),
    "on_retriever_start": ("serialized", "query"),
    "on_retriever_end": ("documents",),
    "on_retriever_error": ("error",),
    "on_text": ("text",),
    "on_retry": ("retry_state",),
    "on_custom_event": ("name", "data"),
    "on_stream_event": ("event",),
}


def granted_params(hook: str, requested: set[str] | None = None) -> dict[str, str | None]:
    """Parameters forwarded for `hook`: the contract, narrowed by a manifest.

    `requested` is the set of parameter names the handler's manifest asks for.
    None means "no manifest": the full contract is granted (compatibility goal G4).
    Anything requested outside the contract is silently not granted.
    """
    _, _, contract = HOOK_CONTRACTS[hook]
    if requested is None:
        return dict(contract)
    return {p: d for p, d in contract.items() if p in requested}


def allowed_domains(hook: str) -> set[str]:
    """Sensitive domains the contract justifies for `hook` (used by the evaluation)."""
    _, _, contract = HOOK_CONTRACTS[hook]
    return {d for d in contract.values() if d is not None}
