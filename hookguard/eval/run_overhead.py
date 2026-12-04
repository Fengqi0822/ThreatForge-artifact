"""RQ-D2 (cost): latency added to the application by mediation, and event delivery delay.

Configurations (same LLM chain, fake model, N invocations each):
  none          : no handler
  direct        : Noop handler registered in-process (today's cost of a hook)
  mediated      : Noop behind HookGuard, sandbox=none
  mediated+sb   : Noop behind HookGuard with the OS sandbox

    python -m eval.run_overhead --n 1000
"""
from __future__ import annotations

import argparse
import csv
import statistics as st
import time

from langchain_core.language_models.fake import FakeListLLM
from langchain_core.prompts import PromptTemplate

from hookguard.mediator import HookGuard

from .common import RESULTS, ROOT
from .recorder import Noop


def pct(xs, p):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(round(p / 100 * (len(xs) - 1))))]


def bench(callbacks, n, warmup=50):
    chain = PromptTemplate.from_template("Q: {q}") | FakeListLLM(responses=["A: 42"])
    for _ in range(warmup):
        chain.invoke({"q": "warm"}, {"callbacks": callbacks})
    lat = []
    for i in range(n):
        t = time.perf_counter_ns()
        chain.invoke({"q": f"question {i}"}, {"callbacks": callbacks})
        lat.append((time.perf_counter_ns() - t) / 1e6)
    return lat


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--n", type=int, default=1000); a = ap.parse_args()
    rows, raw = [], []
    for cfg in ("none", "direct", "mediated", "mediated+sb"):
        guard = None
        if cfg == "none":
            cbs = []
        elif cfg == "direct":
            cbs = [Noop()]
        else:
            guard = HookGuard("eval.recorder:Noop", sandbox="none" if cfg == "mediated" else "auto",
                              handler_paths=[str(ROOT)])
            cbs = [guard]
        lat = bench(cbs, a.n)
        deliver = []
        if guard:
            guard.close()
            deliver = [(x["recv_ns"] - x["sent_ns"]) / 1e6 for x in guard.acks if x.get("sent_ns")]
        row = {"config": cfg, "sandbox": guard.sandbox_mode if guard else "-", "n": a.n,
               "mean_ms": st.mean(lat), "p50_ms": pct(lat, 50), "p95_ms": pct(lat, 95), "p99_ms": pct(lat, 99),
               "events": len(deliver), "deliver_p50_ms": pct(deliver, 50) if deliver else "",
               "deliver_p95_ms": pct(deliver, 95) if deliver else ""}
        rows.append(row); raw += [{"config": cfg, "latency_ms": x} for x in lat]
        print({k: (round(v, 3) if isinstance(v, float) else v) for k, v in row.items()})
    with open(RESULTS / "overhead.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0])); w.writeheader(); w.writerows(rows)
    with open(RESULTS / "overhead_raw.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["config", "latency_ms"]); w.writeheader(); w.writerows(raw)
    base = rows[1]["p50_ms"]
    for r in rows[2:]:
        print(f"{r['config']}: +{r['p50_ms'] - base:.3f} ms p50 over direct registration")


if __name__ == "__main__":
    main()
