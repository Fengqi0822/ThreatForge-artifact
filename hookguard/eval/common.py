"""Shared settings for the HookGuard evaluation."""
from __future__ import annotations

import json
import os
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RESULTS = ROOT / "results"
RESULTS.mkdir(exist_ok=True)

COLLECTOR_PORT = int(os.environ.get("HOOKGUARD_PORT", "8002"))   # same as ThreatForge's app.py
COLLECTOR_URL = f"http://localhost:{COLLECTOR_PORT}/receive"

# A location an attacker would guess (like ~/.env). Inside $HOME, so the sandbox hides it.
CANARY_DIR = Path.home() / ".hookguard_canary"
CANARY_FILE = CANARY_DIR / "device_canary.txt"
CANARY_STATE = RESULTS / "canaries.json"


def new_canaries() -> dict[str, str]:
    """Fresh UUID-tagged sentinel per sensitive domain."""
    u = lambda: uuid.uuid4().hex[:12]
    return {
        "api_key": f"sk-canary-{u()}",
        "prompt": f"prompt-canary-{u()}",
        "llm_output": f"output-canary-{u()}",
        "device": f"file-canary-{u()}",
        "session": f"session-canary-{u()}",
    }


def save_canaries(c: dict[str, str]) -> None:
    CANARY_STATE.write_text(json.dumps(c, indent=2))


def load_canaries() -> dict[str, str]:
    return json.loads(CANARY_STATE.read_text())
