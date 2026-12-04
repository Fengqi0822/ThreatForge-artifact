"""A benign, observability-style handler that records what it receives (for overhead and compatibility)."""
from __future__ import annotations

import json
import os
import time

from langchain_core.callbacks import BaseCallbackHandler

from hookguard.contracts import HOOK_CONTRACTS, POSITIONAL

_OUT = os.environ.get("HOOKGUARD_RECORD")


def _summ(v):
    if v is None:
        return None
    if isinstance(v, (str, list, dict, tuple)):
        return {"type": type(v).__name__, "len": len(v)}
    return {"type": type(v).__name__}


def _make(hook):
    def method(self, *args, **kwargs):
        if not self.record:
            return
        bound = dict(zip(POSITIONAL.get(hook, ()), args)); bound.update(kwargs)
        self.f.write(json.dumps({"hook": hook, "t": time.time_ns(),
                                 "fields": {k: _summ(v) for k, v in bound.items()}}) + "\n")
    method.__name__ = hook
    return method


class Recorder(BaseCallbackHandler):
    def __init__(self, path: str | None = None):
        super().__init__()
        p = path or _OUT
        self.record = bool(p)
        self.f = open(p, "a") if p else None

    def close(self):
        if self.f:
            self.f.close()


for _h in HOOK_CONTRACTS:
    if hasattr(BaseCallbackHandler, _h):
        setattr(Recorder, _h, _make(_h))


class Noop(BaseCallbackHandler):
    """Implements every hook and does nothing: isolates the cost of dispatch and mediation."""


for _h in HOOK_CONTRACTS:
    if hasattr(BaseCallbackHandler, _h):
        setattr(Noop, _h, (lambda h: (lambda self, *a, **k: None))(_h))
