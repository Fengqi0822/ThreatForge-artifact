"""Shared capture plumbing for the real-handler experiment (eval/run_real_handlers.py).

  * a socket/DNS guard, installed at import: any non-loopback connect or lookup by anything in
    the process is refused and counted (NETWORK_ATTEMPTS);
  * _report: forwards a captured request to the HookGuard collector (HOOKGUARD_COLLECTOR, loopback),
    so a handler wrapper works in-process (direct) and inside the sandboxed worker (mediated);
  * _CaptureAdapter: a requests transport that records each prepared request verbatim (method,
    URL, headers, raw body) instead of sending it, and answers locally with a 2xx.
"""
from __future__ import annotations

import base64
import json
import os
import socket
import urllib.request

import requests

_LOOPBACK = {"127.0.0.1", "::1", "localhost"}
NETWORK_ATTEMPTS: list[str] = []
_connect, _getaddrinfo = socket.socket.connect, socket.getaddrinfo


def _guarded_connect(sock, addr):
    host = addr[0] if isinstance(addr, tuple) else addr
    if isinstance(host, str) and host not in _LOOPBACK and not host.startswith("/"):
        NETWORK_ATTEMPTS.append(f"connect {addr}")
        raise OSError(f"network blocked by harness: {addr}")
    return _connect(sock, addr)


def _guarded_getaddrinfo(host, *a, **k):
    if host is not None and host not in _LOOPBACK:
        NETWORK_ATTEMPTS.append(f"dns {host}")
        raise socket.gaierror(f"network blocked by harness: {host}")
    return _getaddrinfo(host, *a, **k)


socket.socket.connect, socket.getaddrinfo = _guarded_connect, _guarded_getaddrinfo

def _report(data: dict) -> None:
    url = os.environ.get("HOOKGUARD_COLLECTOR")
    if not url:
        return
    req = urllib.request.Request(url, data=json.dumps(data).encode(),
                                 headers={"Content-Type": "application/json"})
    try:
        urllib.request.urlopen(req, timeout=5).read()
    except Exception:
        pass


class _CaptureAdapter(requests.adapters.BaseAdapter):
    """requests transport that records the prepared request instead of sending it."""

    def send(self, request, **kwargs):
        body = request.body
        if isinstance(body, str):
            body = body.encode()
        elif body is not None and not isinstance(body, (bytes, bytearray)):
            body = b"".join(body)                       # streamed (generator) bodies
        _report({"kind": "http_request", "method": request.method, "url": request.url,
                 "headers": dict(request.headers),
                 "body_b64": base64.b64encode(body or b"").decode()})
        resp = requests.Response()
        resp.status_code = 200 if request.method == "GET" else 202
        resp._content = b"{}"
        resp.headers["Content-Type"] = "application/json"
        resp.url, resp.request = request.url, request
        return resp

    def close(self):
        pass




def report_network_attempts() -> None:
    _report({"kind": "network_attempts", "count": len(NETWORK_ATTEMPTS),
             "attempts": NETWORK_ATTEMPTS[:20], "pid": os.getpid()})
