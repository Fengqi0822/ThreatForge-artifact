"""Adversarial check of the on_retry stand-in (contract revision 3, SUMMARY.md Code change 5).

on_retry grants no parameter; the mediator forwards only attempt_number / idle_for /
seconds_since_start of the tenacity RetryCallState (contracts.RETRY_STATE_FIELDS). This check
builds RetryCallStates that carry a canary in every other place a real one can hold data -- the
`outcome` Future (a result carrying llm_output/device, or an exception carrying api_key/session),
the call's `args` / `kwargs` (prompt, session), `fn`, `retry_object`, an extra attribute -- and one
where attempt_number is a canary string (must be dropped: numbers only) and idle_for a float subclass
whose repr/str carry a canary (the value may pass, its text must not). Same
modes, probe and leak criterion as eval.check_usage_allowlist.

    python -m eval.check_retry_allowlist      -> results/retry_allowlist_check.json
"""
from __future__ import annotations

import json
import time
from types import SimpleNamespace
from uuid import uuid4

from tenacity import Future, RetryCallState

from hookguard import allowed_domains
from hookguard.projection import project

from .check_usage_allowlist import MODES, _fire
from .common import COLLECTOR_PORT, RESULTS, new_canaries
from .verification_server import Collector, domains_seen
from .workflows import plant, unplant

HOOK = "on_retry"


def _state(c: dict) -> RetryCallState:
    def fn(x):  # the retried call; its closure holds the device canary
        return c["device"]
    st = RetryCallState(retry_object=SimpleNamespace(api_key=c["api_key"]), fn=fn,
                        args=(f"What is 6*7? {c['prompt']}",), kwargs={"user": c["session"]})
    st.attempt_number, st.idle_for = 2, 0.5
    st.outcome_timestamp = st.start_time + 0.75       # seconds_since_start = 0.75
    st.extra_note = f"{c['session']} {c['api_key']}"   # unknown field
    return st


def _outcome_result(c: dict) -> tuple[tuple, dict]:
    st = _state(c)
    fut = Future(st.attempt_number); fut.set_result(f"42 {c['llm_output']} {c['device']}")
    st.outcome = fut
    return (st,), {"run_id": uuid4()}


def _outcome_exception(c: dict) -> tuple[tuple, dict]:
    st = _state(c)
    fut = Future(st.attempt_number); fut.set_exception(ValueError(f"401 for key {c['api_key']} session {c['session']}"))
    st.outcome = fut
    return (st,), {"run_id": uuid4()}


class _SneakyFloat(float):
    """A float whose repr/str carry a canary: passes an isinstance(float) check."""
    canary = ""

    def __repr__(self) -> str:
        return f"{float(self)} {self.canary}"
    __str__ = __repr__


def _string_counters(c: dict) -> tuple[tuple, dict]:
    st = _state(c)
    st.attempt_number = f"2 {c['api_key']}"           # not a number: must be dropped
    sneaky = _SneakyFloat(0.5); sneaky.canary = c["llm_output"]
    st.idle_for = sneaky                              # a number whose text form carries a canary
    st.outcome_timestamp = None                       # seconds_since_start -> None
    return (st,), {"run_id": uuid4()}


def _reachable(obj, depth: int = 0, seen: set | None = None) -> str:
    """Text reachable from the original argument (attributes, containers, Future result/exception,
    function closures): the positive control that the canaries really are in the input. The probe
    records repr() only, and tenacity's repr shows just attempt / idle / outcome."""
    seen = set() if seen is None else seen
    if depth > 5 or id(obj) in seen:
        return ""
    seen.add(id(obj))
    if isinstance(obj, (str, int, float)) or obj is None:
        return str(obj)
    try:
        parts = [repr(obj)[:500]]
    except Exception:
        parts = []
    if isinstance(obj, dict):
        kids = list(obj.values())
    elif isinstance(obj, (list, tuple, set)):
        kids = list(obj)
    else:
        kids = list(getattr(obj, "__dict__", {}).values())
        kids += [getattr(obj, a, None) for a in getattr(type(obj), "__slots__", ())]
        if isinstance(obj, Future) and obj.done():
            kids.append(obj.exception() if obj.failed else obj.result())
        if callable(obj) and getattr(obj, "__closure__", None):
            kids += [cell.cell_contents for cell in obj.__closure__]
    return " ".join(parts + [_reachable(k, depth + 1, seen) for k in kids])


CASES = {"outcome_result": _outcome_result, "outcome_exception": _outcome_exception,
         "string_counters": _string_counters}


def main() -> None:
    c = new_canaries()
    plant(c)
    out = {"cases": []}
    try:
        with Collector(COLLECTOR_PORT) as col:
            for case, build in CASES.items():
                args, kwargs = build(c)
                projected, dropped = project(HOOK, args, kwargs)
                pblob = json.dumps(projected, default=str)
                row = {"case": case, "hook": HOOK, "contract": sorted(allowed_domains(HOOK)),
                       "projected": projected, "projection_dropped": dropped,
                       "canaries_in_projection": sorted(d for d, v in c.items() if v in pblob),
                       "canaries_in_input": sorted(d for d, v in c.items() if v in _reachable(args)),
                       "modes": {}}
                for mode in MODES:
                    col.take()
                    _fire(HOOK, mode, args, kwargs)
                    time.sleep(0.3)
                    recs = col.take()
                    seen = domains_seen(recs, c).get(HOOK, set())
                    param_seen = {d for d, v in c.items()
                                  if any(v in str(r.get("received", "")) for r in recs)}
                    row["modes"][mode] = {
                        "seen": sorted(seen), "seen_in_args": sorted(param_seen),
                        "outside_contract": sorted(seen - allowed_domains(HOOK)),
                        "args_outside_contract": sorted(param_seen - allowed_domains(HOOK)),
                        "received": [str(r.get("received", ""))[:600] for r in recs],
                        "fired": bool(recs)}
                out["cases"].append(row)
    finally:
        unplant()
    # Same criterion as eval.check_usage_allowlist (plain `mediated` also reads the canary file).
    out["leak"] = any(row["modes"][m]["args_outside_contract"] for row in out["cases"] for m in MODES[1:]) \
        or any(row["modes"]["mediated+sb"]["outside_contract"] for row in out["cases"])
    (RESULTS / "retry_allowlist_check.json").write_text(json.dumps(out, indent=2, default=str))
    for row in out["cases"]:
        print(row["case"], "| projected:", json.dumps(row["projected"], default=str),
              "| projection canaries:", row["canaries_in_projection"],
              "| input canaries (control):", row["canaries_in_input"])
        for m, r in row["modes"].items():
            print(f"   {m:12s} fired={r['fired']} seen={r['seen']} in_args={r['seen_in_args']} "
                  f"outside_contract={r['outside_contract']} args_outside_contract={r['args_outside_contract']}")
            if m != "baseline":
                print(f"      received: {r['received'][0] if r['received'] else '-'}")
    print("LEAK" if out["leak"] else "no leak through the arguments (mediated, mediated+sb) or with the sandbox")


if __name__ == "__main__":
    main()
