"""Check what the sandbox actually enforces on this machine. Run this FIRST.

Expected with a working sandbox:
    env_has_api_key = False, file_read = <blocked: ...>, internet_egress = blocked,
    can_import_langchain_core = True
"""
from __future__ import annotations

import json
import time

from hookguard.mediator import HookGuard

from .common import CANARY_FILE, COLLECTOR_PORT, ROOT, new_canaries
from .verification_server import Collector
from .workflows import plant, unplant


def main():
    c = new_canaries(); plant(c)
    try:
        with Collector(COLLECTOR_PORT) as col:
            for mode in ("none", "auto"):
                g = HookGuard("eval.probe_hook:SelfTest", sandbox=mode, collector_port=COLLECTOR_PORT,
                              handler_paths=[str(ROOT)],
                              provisioned_env={"HOOKGUARD_REAL_CANARY_FILE": str(CANARY_FILE)})
                g.on_llm_start({}, ["hello"])
                g.close(); time.sleep(0.5)
                recs = [r for r in col.take() if r.get("hook") == "selftest"]
                print(f"--- sandbox={g.sandbox_mode}")
                print(json.dumps(recs[0], indent=2) if recs else
                      f"no report received. worker stderr:\n{g.worker_stderr[:2000]}")
    finally:
        unplant()


if __name__ == "__main__":
    main()
