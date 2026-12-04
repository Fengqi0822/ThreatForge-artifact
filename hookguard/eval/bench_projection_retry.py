"""Diagnostic: in-process cost of the revision-3 on_retry branch in projection.project().

Times project() over the 6 events one overhead-chain invocation produces (PromptTemplate |
FakeListLLM: 2x chain start/end, llm start/end), with the current projection and with the same
source minus the `retry_state` branch (= revision 2), interleaved, 7 x 20000 invocations each.

    python -m eval.bench_projection_retry   -> results/projection_retry_microbench.txt
"""
from __future__ import annotations

import inspect
import statistics as st
import time
import types
import uuid

from langchain_core.outputs import Generation, LLMResult

import hookguard.projection as P

from .common import RESULTS

_BRANCH = '''        elif k == "retry_state" and hook in RETRY_STATE_HOOKS:
            out[k] = _retry_counters(v)
'''


def _rev2_project():
    src = inspect.getsource(P)
    assert _BRANCH in src
    mod = types.ModuleType("hookguard.proj_rev2")
    mod.__package__ = "hookguard"
    exec(compile(src.replace(_BRANCH, ""), "proj_rev2", "exec"), mod.__dict__)
    return mod.project


def _events():
    rid = uuid.uuid4()
    return [
        ("on_chain_start", ({"name": "x"}, {"q": "question 1"}),
         {"run_id": rid, "parent_run_id": None, "tags": [], "metadata": {}, "name": "RunnableSequence"}),
        ("on_chain_start", ({}, {"q": "question 1"}),
         {"run_id": rid, "parent_run_id": rid, "tags": ["seq:step:1"], "metadata": {}, "run_type": "prompt",
          "name": "PromptTemplate"}),
        ("on_chain_end", ("Q: question 1",), {"run_id": rid, "parent_run_id": rid, "tags": []}),
        ("on_llm_start", ({"repr": "x"}, ["Q: question 1"]),
         {"run_id": rid, "parent_run_id": rid, "tags": [], "metadata": {},
          "invocation_params": {"responses": ["A: 42"], "_type": "fake-list", "stop": None},
          "options": {"stop": None}, "name": None, "batch_size": 1}),
        ("on_llm_end", (LLMResult(generations=[[Generation(text="A: 42")]]),),
         {"run_id": rid, "parent_run_id": rid, "tags": []}),
        ("on_chain_end", ("A: 42",), {"run_id": rid, "parent_run_id": None, "tags": []}),
    ]


def main() -> None:
    events, rev2 = _events(), _rev2_project()

    def bench(proj, n: int = 20000) -> float:
        t = time.perf_counter_ns()
        for _ in range(n):
            for h, a, k in events:
                proj(h, a, k)
        return (time.perf_counter_ns() - t) / n / 1000          # microseconds per invocation

    res = {"rev2": [], "rev3": []}
    for _ in range(7):
        res["rev2"].append(bench(rev2))
        res["rev3"].append(bench(P.project))
    lines = [f"{k}: median {st.median(v):.3f} us per invocation (6 events); runs "
             + ", ".join(f"{x:.3f}" for x in v) for k, v in res.items()]
    lines.append(f"rev3 - rev2: {st.median(res['rev3']) - st.median(res['rev2']):.3f} us per invocation")
    (RESULTS / "projection_retry_microbench.txt").write_text("\n".join(lines) + "\n")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
