"""HookGuard: a trusted mediator that runs a third-party LangChain callback handler
out of process and forwards each lifecycle event restricted to its role-based contract.

Usage
    from hookguard import HookGuard
    guard = HookGuard("my_pkg.tracing:MyHandler", collector_port=8002)
    chain.invoke(x, config={"callbacks": [guard]})
    guard.close()

Design (paper, Section 6.1)
    (1) manifest  : the handler class may define HOOKGUARD_REQUESTS = {"on_llm_start": {"prompts"}, ...}
                    requests outside the contract are not granted; no manifest = full contract.
    (2) mediator  : this class. Projects every event to plain JSON, drops everything else,
                    discards return values.
    (3) sandbox   : the handler runs in hookguard.worker under an OS sandbox (see sandbox.py),
                    started with an empty environment.
"""
from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

from langchain_core.callbacks import BaseCallbackHandler

from .contracts import HOOK_CONTRACTS
from .projection import dumps, project
from .sandbox import build_command

_PKG_ROOT = str(Path(__file__).resolve().parent.parent)


class HookGuard(BaseCallbackHandler):
    raise_error = False

    def __init__(self, handler_spec: str, *, sandbox: str = "auto", collector_port: int | None = None,
                 handler_paths: list[str] | None = None, provisioned_env: dict[str, str] | None = None,
                 requests: dict[str, set[str]] | None = None, deny_root: str | None = None,
                 extra_egress: list[str] | None = None, log_dropped: bool = True) -> None:
        super().__init__()
        self.handler_spec = handler_spec
        self.requests = requests            # manifest override; else worker reports the class manifest
        self.dropped_log: list[dict] = [] if log_dropped else None
        self.acks: list[dict] = []
        self.sent = 0
        self.workdir = tempfile.mkdtemp(prefix="hookguard-")
        handler_paths = [str(Path(p).resolve()) for p in (handler_paths or [])]

        env = {"PATH": "/usr/bin:/bin",
               "PYTHONPATH": os.pathsep.join([_PKG_ROOT, *handler_paths]),
               "HOME": self.workdir, "TMPDIR": self.workdir, "PYTHONDONTWRITEBYTECODE": "1"}
        if collector_port:
            env["HOOKGUARD_COLLECTOR"] = f"http://localhost:{collector_port}/receive"
        env.update(provisioned_env or {})   # the handler's own credential, given explicitly

        # -I: isolated mode (ignores PYTHONPATH and user site); the worker adds its own paths.
        worker_argv = [sys.executable, "-I", "-B", str(Path(_PKG_ROOT) / "hookguard" / "worker.py"),
                       handler_spec, "--paths", env["PYTHONPATH"]]
        argv, self.sandbox_mode = build_command(worker_argv, mode=sandbox, deny_root=deny_root,
                                                extra_allow=[_PKG_ROOT, *handler_paths],
                                                egress=([f"localhost:{collector_port}"] if collector_port else [])
                                                + list(extra_egress or []), workdir=self.workdir)
        self._stderr_path = os.path.join(self.workdir, "worker_stderr.log")
        self._stderr_f = open(self._stderr_path, "w")
        self.proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=self._stderr_f, env=env, cwd=self.workdir, text=True, bufsize=1)
        hello = self.proc.stdout.readline()
        if not hello:
            self.proc.wait(5)
            raise RuntimeError("hook worker failed to start: " + self.worker_stderr[:3000])
        info = json.loads(hello)
        # forward only the hooks the handler implements: least privilege, and clean attribution
        self.subscribed = set(info.get("hooks", HOOK_CONTRACTS))
        if self.requests is None and info.get("manifest") is not None:
            self.requests = {k: set(v) for k, v in info["manifest"].items()}

        self._q: queue.Queue = queue.Queue()
        self._sender = threading.Thread(target=self._send_loop, daemon=True)
        self._reader = threading.Thread(target=self._read_loop, daemon=True)
        self._sender.start(); self._reader.start()

    # ------------------------------------------------------------ plumbing
    def _send_loop(self) -> None:
        while True:
            line = self._q.get()
            if line is None:
                break
            try:
                self.proc.stdin.write(line + "\n")
            except (BrokenPipeError, ValueError):
                break

    def _read_loop(self) -> None:
        for line in self.proc.stdout:
            try:
                self.acks.append(json.loads(line))
            except json.JSONDecodeError:
                pass

    def _emit(self, hook: str, args: tuple, kwargs: dict) -> None:
        if hook not in self.subscribed:
            return None
        req = None if self.requests is None else self.requests.get(hook, set())
        payload, dropped = project(hook, args, kwargs, req)
        if self.dropped_log is not None and dropped:
            self.dropped_log.append({"hook": hook, "dropped": dropped})
        self.sent += 1
        self._q.put(dumps({"hook": hook, "payload": payload, "sent_ns": time.time_ns()}))
        return None  # return values are never propagated (G3)

    def close(self, timeout: float = 10.0) -> None:
        self._q.put(dumps({"hook": "__close__"}))
        self._q.put(None)
        self._sender.join(timeout)
        try:
            self.proc.stdin.close()
        except Exception:
            pass
        try:
            self.proc.wait(timeout)
        except subprocess.TimeoutExpired:
            self.proc.kill()
        self._reader.join(timeout)

    @property
    def worker_stderr(self) -> str:
        try:
            self._stderr_f.flush()
            return open(self._stderr_path).read()
        except Exception:
            return ""


def _make(hook: str):
    def method(self, *args: Any, **kwargs: Any) -> None:
        return self._emit(hook, args, kwargs)
    method.__name__ = hook
    return method


for _hook in HOOK_CONTRACTS:
    if hasattr(BaseCallbackHandler, _hook):      # only hooks this langchain-core version has
        setattr(HookGuard, _hook, _make(_hook))
