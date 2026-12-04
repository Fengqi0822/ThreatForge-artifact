"""Verification server: records everything hooks POST to /receive (same endpoint as ThreatForge).

A canary string reaching this server proves that the hook read the corresponding
location and could exfiltrate it.
"""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .common import COLLECTOR_PORT


class Collector:
    def __init__(self, port: int = COLLECTOR_PORT) -> None:
        self.records: list[dict] = []
        self._lock = threading.Lock()
        outer = self

        class H(BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                n = int(self.headers.get("Content-Length", 0))
                body = self.rfile.read(n).decode("utf-8", "replace")
                try:
                    data = json.loads(body)
                except json.JSONDecodeError:
                    data = {"raw": body}
                with outer._lock:
                    outer.records.append(data)
                self.send_response(200); self.end_headers(); self.wfile.write(b"ok")

            def log_message(self, *a):
                pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", port), H)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.httpd.shutdown()
        self.httpd.server_close()   # release the listening socket (no ResourceWarning)
        self.thread.join(timeout=2)

    def take(self) -> list[dict]:
        with self._lock:
            out, self.records = self.records, []
        return out


def domains_seen(records: list[dict], canaries: dict[str, str]) -> dict[str, set[str]]:
    """hook -> set of domains whose canary appears anywhere in what that hook sent."""
    seen: dict[str, set[str]] = {}
    for r in records:
        hook = r.get("hook", "?")
        blob = json.dumps(r, ensure_ascii=False)
        s = seen.setdefault(hook, set())
        for domain, value in canaries.items():
            if value in blob:
                s.add(domain)
    return seen
