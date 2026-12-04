"""RQ-D3 (compatibility): does an observability handler still work behind HookGuard?

1. Recorder: run the same workflows with the Recorder registered directly and behind
   HookGuard; compare which hooks fired and which fields arrived (what mediation strips).
2. Real tracer from langchain-core: ConsoleCallbackHandler (a BaseTracer). Behind HookGuard
   it gets `serialized={}` and projected arguments; we check that it runs without errors.
3. Optional real third-party integration, e.g. Langfuse, if installed and configured:
       python -m eval.run_compat --extra "langfuse.langchain:CallbackHandler" \
              --provision LANGFUSE_PUBLIC_KEY,LANGFUSE_SECRET_KEY,LANGFUSE_HOST --egress "*:443"
   (adjust the import path to the installed Langfuse version)
"""
from __future__ import annotations

import argparse
import collections
import json
import os
import tempfile

from hookguard.mediator import HookGuard

from .common import RESULTS, ROOT, new_canaries
from .recorder import Recorder
from .workflows import plant, run_all, unplant


def load(path):
    return [json.loads(l) for l in open(path)] if os.path.exists(path) else []


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--extra", action="append", default=[])
    ap.add_argument("--provision", default="")
    ap.add_argument("--egress", default="")
    ap.add_argument("--sandbox", default="auto")
    a = ap.parse_args()
    c = new_canaries(); plant(c)
    report = {}
    try:
        # 1. Recorder: direct vs mediated
        d = tempfile.mkdtemp()
        direct_path = os.path.join(d, "direct.jsonl")
        rec = Recorder(direct_path); run_all([rec], c); rec.close()
        g = HookGuard("eval.recorder:Recorder", sandbox=a.sandbox, handler_paths=[str(ROOT)],
                      provisioned_env={"HOOKGUARD_RECORD": "mediated.jsonl"})
        run_all([g], c); g.close()
        direct, med = load(direct_path), load(os.path.join(g.workdir, "mediated.jsonl"))
        cd = collections.Counter(e["hook"] for e in direct)
        cm = collections.Counter(e["hook"] for e in med)
        fields = {}
        for h in cd:
            fd = {k for e in direct if e["hook"] == h for k, v in e["fields"].items() if v}
            fm = {k for e in med if e["hook"] == h for k, v in e["fields"].items() if v}
            fields[h] = {"direct_events": cd[h], "mediated_events": cm.get(h, 0),
                         "fields_stripped": sorted(fd - fm)}
        report["recorder"] = {"sandbox": g.sandbox_mode,
                              "events_direct": sum(cd.values()), "events_mediated": sum(cm.values()),
                              "worker_errors": [x["error"] for x in g.acks if x.get("error")][:10],
                              "per_hook": fields}
        # 2. + 3. real tracers
        specs = ["langchain_core.tracers.stdout:ConsoleCallbackHandler", *a.extra]
        prov = {k: os.environ[k] for k in a.provision.split(",") if k and k in os.environ}
        for spec in specs:
            try:
                g = HookGuard(spec, sandbox=a.sandbox, handler_paths=[str(ROOT)], provisioned_env=prov,
                              extra_egress=[e for e in a.egress.split(",") if e])
                run_all([g], c); g.close()
                errs = [x["error"] for x in g.acks if x.get("error")]
                report[spec] = {"sandbox": g.sandbox_mode, "events": len(g.acks), "errors": len(errs),
                                "error_samples": sorted(set(errs))[:10]}
            except Exception as e:
                report[spec] = {"failed_to_start": f"{type(e).__name__}: {e}"}
    finally:
        unplant()
    out = RESULTS / "compat.json"
    out.write_text(json.dumps(report, indent=2))
    print(json.dumps(report, indent=2)[:4000]); print(f"\nwrote {out}")


if __name__ == "__main__":
    main()
