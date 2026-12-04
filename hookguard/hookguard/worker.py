"""Hook worker: runs one third-party callback handler inside the sandbox.

Protocol (JSON lines)
    stdout, first line : {"ready": true, "manifest": {...} | null}
    stdin, each line   : {"hook": "...", "payload": {...}, "sent_ns": int}
    stdout, each event : {"hook": "...", "sent_ns": int, "recv_ns": int, "done_ns": int, "error": str|null}
"""
from __future__ import annotations

import importlib
import json
import os
import sys
import time


def main() -> None:
    proto = sys.stdout          # protocol channel; the handler's own prints go to stderr
    sys.stdout = sys.stderr
    spec = sys.argv[1]
    if "--paths" in sys.argv:
        for p in reversed(sys.argv[sys.argv.index("--paths") + 1].split(os.pathsep)):
            if p and p not in sys.path:
                sys.path.insert(0, p)

    from hookguard.contracts import HOOK_CONTRACTS  # noqa: E402
    from hookguard.projection import rehydrate  # noqa: E402
    from langchain_core.callbacks import BaseCallbackHandler  # noqa: E402

    mod_name, _, cls_name = spec.partition(":")
    cls = getattr(importlib.import_module(mod_name), cls_name)
    handler = cls()
    manifest = getattr(cls, "HOOKGUARD_REQUESTS", None)
    if manifest is not None:
        manifest = {k: sorted(v) for k, v in manifest.items()}
    hooks = [h for h in HOOK_CONTRACTS
             if getattr(cls, h, None) is not None and getattr(cls, h, None) is not getattr(BaseCallbackHandler, h, None)]
    print(json.dumps({"ready": True, "manifest": manifest, "hooks": hooks}), file=proto, flush=True)

    for line in sys.stdin:
        recv = time.time_ns()
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue
        hook = msg.get("hook")
        if hook == "__close__":
            close = getattr(handler, "close", None) or getattr(handler, "flush", None)
            if callable(close):
                try:
                    close()
                except Exception:
                    pass
            break
        err = None
        fn = getattr(handler, hook, None)
        if callable(fn):
            try:
                args, kwargs = rehydrate(hook, msg.get("payload", {}))
                try:
                    fn(*args, **kwargs)    # return value discarded
                except NotImplementedError:
                    # Same fallback as langchain_core.callbacks.manager.handle_event: handlers without
                    # chat-model support get on_llm_start with the messages as buffer strings.
                    if hook != "on_chat_model_start":
                        raise
                    from langchain_core.messages import get_buffer_string
                    handler.on_llm_start(args[0], [get_buffer_string(m) for m in args[1]], *args[2:], **kwargs)
            except Exception as e:         # a failing hook never affects the application
                err = f"{type(e).__name__}: {e}"[:300]
        print(json.dumps({"hook": hook, "sent_ns": msg.get("sent_ns"), "recv_ns": recv,
                          "done_ns": time.time_ns(), "error": err}), file=proto, flush=True)


if __name__ == "__main__":
    main()
