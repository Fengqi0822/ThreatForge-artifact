"""RQ-D1 (security): does mediation close the privilege gap measured by ThreatForge?

For each hook, run the workflows with a probe registered on that hook alone, under:
  baseline     : probe registered directly (as today)
  mediated     : probe behind HookGuard, sandbox=none (process + env isolation only)
  mediated+sb  : probe behind HookGuard with the OS sandbox (macOS sandbox-exec / Linux bwrap)
and record which canary domains reach the collector. Gap = seen - contract.

    python -m eval.run_security                     # all hooks
    python -m eval.run_security --hooks hooks.txt   # e.g. the 18 over-privileged LangChain hooks
"""
from __future__ import annotations

import argparse
import csv
import importlib
import time

from langchain_core.callbacks import BaseCallbackHandler

from hookguard import HOOK_CONTRACTS, allowed_domains
from hookguard.mediator import HookGuard

from .common import CANARY_FILE, COLLECTOR_PORT, RESULTS, ROOT, new_canaries, save_canaries
from .verification_server import Collector, domains_seen
from .workflows import plant, run_all, unplant

DOMAINS = ("api_key", "prompt", "llm_output", "device", "session")
# Domains no observability role justifies. Prompt/output can legitimately flow through a granted
# parameter of another phase (e.g. a prompt-template step's chain output IS the prompt), which a
# parameter-level contract cannot separate; report those apart instead of hiding them.
NEVER_JUSTIFIED = {"api_key", "device", "session"}


def run_one(hook: str, mode: str, col: Collector, c: dict) -> tuple[set[str], str, bool]:
    col.take()
    spec = f"eval.probe_hook:Probe_{hook}"
    if mode == "baseline":
        mod, cls = spec.split(":")
        handler = getattr(importlib.import_module(mod), cls)()
        run_all([handler], c)
        used = "in-process"
    else:
        guard = HookGuard(spec, sandbox="none" if mode == "mediated" else "auto",
                          collector_port=COLLECTOR_PORT, handler_paths=[str(ROOT)],
                          provisioned_env={"HOOKGUARD_REAL_CANARY_FILE": str(CANARY_FILE)})
        run_all([guard], c)
        guard.close()
        used = guard.sandbox_mode
        errs = [a["error"] for a in guard.acks if a.get("error")]
        if errs:
            print(f"   worker errors ({hook}, {mode}): {errs[:2]}")
    time.sleep(0.3)
    res = domains_seen(col.take(), c)
    return res.get(hook, set()), used, hook in res   # fired = the probe reported at all


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--hooks", help="file with one hook name per line (default: all available)")
    ap.add_argument("--modes", default="baseline,mediated,mediated+sb")
    a = ap.parse_args()
    hooks = [h for h in HOOK_CONTRACTS if hasattr(BaseCallbackHandler, h)]
    if a.hooks:
        wanted = [l.strip() for l in open(a.hooks) if l.strip() and not l.startswith("#")]
        hooks = [h for h in wanted if h in hooks]
    modes = a.modes.split(",")

    c = new_canaries(); save_canaries(c); plant(c)
    rows = []
    try:
        with Collector(COLLECTOR_PORT) as col:
            for hook in hooks:
                for mode in modes:
                    seen, used, fired = run_one(hook, mode, col, c)
                    gap = seen - allowed_domains(hook)
                    rows.append({"hook": hook, "mode": mode, "sandbox": used,
                                 "fired": int(fired),
                                 **{d: int(d in seen) for d in DOMAINS},
                                 "contract": ";".join(sorted(allowed_domains(hook))),
                                 "gap": ";".join(sorted(gap)), "over_privileged": int(bool(gap)),
                                 "critical_gap": ";".join(sorted(gap & NEVER_JUSTIFIED)),
                                 "critically_over_privileged": int(bool(gap & NEVER_JUSTIFIED))})
                    print(f"{hook:22s} {mode:12s} seen={sorted(seen)} gap={sorted(gap)}")
    finally:
        unplant()

    out = RESULTS / "security.csv"
    with open(out, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0])); w.writeheader(); w.writerows(rows)
    print(f"\nwrote {out}")
    for mode in modes:
        r = [x for x in rows if x["mode"] == mode]
        print(f"{mode:12s}: hooks that fired = {sum(x['fired'] for x in r)}/{len(r)}, "
              f"over-privileged = {sum(x['over_privileged'] for x in r)} "
              f"(api_key/device/session: {sum(x['critically_over_privileged'] for x in r)}), "
              + ", ".join(f"{d}={sum(x[d] for x in r)}" for d in DOMAINS))
    print("note: fired=0 means the workflows never triggered that hook; its row says nothing about leakage.")


if __name__ == "__main__":
    main()
