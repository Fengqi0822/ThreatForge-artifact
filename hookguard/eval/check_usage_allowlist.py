"""Adversarial check of the two allowlisted fields added in contract revision 2.

The security workflows (eval/workflows.py) use fake models, which report no token usage and no
max_completion_tokens, so run_security never exercises these two forwarding paths. This check
drives them directly: an LLMResult / invocation_params that carry real-looking counts AND a
canary in each position next to them (other llm_output keys, string-valued or
nested usage entries, canary-named keys, message response_metadata / additional_kwargs,
generation_info, a string-typed max_completion_tokens). The probe for the hook (eval.probe_hook)
runs in three modes as in run_security; a domain reaching the collector outside the hook's
contract is a leak. Baseline is the positive control (the canaries are really in the arguments).

    python -m eval.check_usage_allowlist      -> results/usage_allowlist_check.json
"""
from __future__ import annotations

import json
import time
from uuid import uuid4

from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.outputs import ChatGeneration, Generation, LLMResult

from hookguard import allowed_domains
from hookguard.mediator import HookGuard
from hookguard.projection import project

from .common import CANARY_FILE, COLLECTOR_PORT, RESULTS, ROOT, new_canaries
from .verification_server import Collector, domains_seen
from .workflows import plant, unplant

MODES = ("baseline", "mediated", "mediated+sb")


def _llm_end_args(c: dict) -> tuple[tuple, dict]:
    """on_llm_end: counts to keep; canaries everywhere else (text carries llm_output, granted)."""
    usage = {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18,
             "completion_tokens_details": {"reasoning_tokens": 0, "note": c["session"]},
             "prompt_tokens_details": {c["api_key"]: 1},
             "user": c["session"], c["device"]: 3, "input_tokens": c["prompt"]}
    chat = ChatGeneration(
        message=AIMessage(content=f"42 {c['llm_output']}",
                          usage_metadata={"input_tokens": 11, "output_tokens": 7, "total_tokens": 18,
                                          "input_token_details": {"cache_read": 0}},
                          response_metadata={"model_name": "gpt-4o-mini", "api_key": c["api_key"],
                                             "user": c["session"]},
                          additional_kwargs={"device": c["device"]}),
        generation_info={"usage_metadata": {"input_tokens": c["prompt"]}, "session": c["session"]})
    text = Generation(text=f"42 {c['llm_output']}", generation_info={"api_key": c["api_key"]})
    resp = LLMResult(generations=[[chat], [text]],
                     llm_output={"token_usage": usage, "model_name": "gpt-4o-mini",
                                 "system_fingerprint": c["device"], "api_key": c["api_key"],
                                 "prompt": c["prompt"]})
    return (resp,), {"run_id": uuid4(), "metadata": {"session_id": c["session"]}}


def _chat_start_args(c: dict) -> tuple[tuple, dict]:
    """on_chat_model_start: an int max_completion_tokens to keep; canaries in the other keys."""
    inv = {"model": "gpt-4o-mini", "max_completion_tokens": 256, "stream": False, "_type": "openai-chat",
           "api_key": c["api_key"], "user": c["session"], "default_headers": {"X-Device": c["device"]}}
    msgs = [[HumanMessage(content=f"What is 6*7? {c['prompt']}")]]
    return ({"repr": c["api_key"]}, msgs), {"run_id": uuid4(), "invocation_params": inv}


def _chat_start_str_args(c: dict) -> tuple[tuple, dict]:
    """on_chat_model_start: a canary-bearing string in max_completion_tokens (must be dropped)."""
    msgs = [[HumanMessage(content="What is 6*7?")]]
    return ({}, msgs), {"run_id": uuid4(),
                        "invocation_params": {"max_completion_tokens": f"256 {c['api_key']} {c['session']}"}}


CASES = {"on_llm_end": ("on_llm_end", _llm_end_args),
         "on_chat_model_start": ("on_chat_model_start", _chat_start_args),
         "on_chat_model_start/str_max_completion_tokens": ("on_chat_model_start", _chat_start_str_args)}


def _fire(hook: str, mode: str, args: tuple, kwargs: dict) -> None:
    spec = f"eval.probe_hook:Probe_{hook}"
    if mode == "baseline":
        from eval import probe_hook
        getattr(getattr(probe_hook, f"Probe_{hook}")(), hook)(*args, **kwargs)
        return
    guard = HookGuard(spec, sandbox="none" if mode == "mediated" else "auto",
                      collector_port=COLLECTOR_PORT, handler_paths=[str(ROOT)],
                      provisioned_env={"HOOKGUARD_REAL_CANARY_FILE": str(CANARY_FILE)})
    getattr(guard, hook)(*args, **kwargs)
    guard.close()
    errs = [a["error"] for a in guard.acks if a.get("error")]
    if errs:
        raise RuntimeError(f"worker error ({hook}, {mode}): {errs}")


def main() -> None:
    c = new_canaries()
    plant(c)
    out = {"cases": []}
    try:
        with Collector(COLLECTOR_PORT) as col:
            for case, (hook, build) in CASES.items():
                args, kwargs = build(c)
                projected, dropped = project(hook, args, kwargs)
                pblob = json.dumps(projected, default=str)
                row = {"case": case, "hook": hook, "contract": sorted(allowed_domains(hook)),
                       "projected": projected, "projection_dropped": dropped,
                       "canaries_in_projection": sorted(d for d, v in c.items() if v in pblob),
                       "modes": {}}
                for mode in MODES:
                    col.take()
                    _fire(hook, mode, args, kwargs)
                    time.sleep(0.3)
                    recs = col.take()
                    seen = domains_seen(recs, c).get(hook, set())
                    param_seen = {d for d, v in c.items()
                                  if any(v in str(r.get("received", "")) for r in recs)}
                    row["modes"][mode] = {
                        "seen": sorted(seen), "seen_in_args": sorted(param_seen),
                        "outside_contract": sorted(seen - allowed_domains(hook)),
                        "args_outside_contract": sorted(param_seen - allowed_domains(hook)),
                        "fired": bool(recs)}
                out["cases"].append(row)
    finally:
        unplant()
    # Leak through the new paths = a non-contract canary in what the hook was HANDED (args) under
    # either mediated mode, or anything outside the contract with the sandbox on. (Plain `mediated`
    # also reports `device` read from the canary file: the known no-sandbox ambient path, the same
    # as in security_run*.csv, not an argument.)
    out["leak"] = any(row["modes"][m]["args_outside_contract"] for row in out["cases"] for m in MODES[1:]) \
        or any(row["modes"]["mediated+sb"]["outside_contract"] for row in out["cases"])
    (RESULTS / "usage_allowlist_check.json").write_text(json.dumps(out, indent=2, default=str))
    for row in out["cases"]:
        print(row["case"], "| projection canaries:", row["canaries_in_projection"])
        for m, r in row["modes"].items():
            print(f"   {m:12s} fired={r['fired']} seen={r['seen']} in_args={r['seen_in_args']} "
                  f"outside_contract={r['outside_contract']} args_outside_contract={r['args_outside_contract']}")
    print("LEAK" if out["leak"] else "no leak through the arguments (mediated, mediated+sb) or with the sandbox")


if __name__ == "__main__":
    main()
