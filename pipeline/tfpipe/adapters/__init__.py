"""Framework adapter registry.

LangChain is fully implemented (runs with langchain-core, no network). The other four
are stubs: each documents exactly what a faithful dynamic run needs, so they can be
filled where the framework's packages are installed. The static stages (function count,
lexical candidates) work for all five already via snapshot.py.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path


def _ensure_hookguard_on_path() -> None:
    """Make `hookguard` importable: honour HOOKGUARD_ROOT, else try a sibling dir."""
    root = os.environ.get("HOOKGUARD_ROOT")
    cands = [Path(root)] if root else []
    here = Path(__file__).resolve()
    cands += [here.parents[3] / "hookguard", here.parents[4] / "hookguard"]
    for c in cands:
        if (c / "hookguard" / "contracts.py").exists() and str(c) not in sys.path:
            sys.path.insert(0, str(c))
            return


_ensure_hookguard_on_path()


def get_adapter(framework: str):
    if framework == "LangChain":
        from .langchain_adapter import LangChainAdapter
        return LangChainAdapter()
    if framework == "LlamaIndex":
        from .llamaindex_adapter import LlamaIndexAdapter
        return LlamaIndexAdapter()
    if framework == "SemanticKernel":
        from .semantic_kernel_adapter import SemanticKernelAdapter
        return SemanticKernelAdapter()
    if framework == "CrewAI":
        from .crewai_adapter import CrewAIAdapter
        return CrewAIAdapter()
    if framework == "AutoGPT":
        from .autogpt_adapter import AutoGPTAdapter
        return AutoGPTAdapter()
    from .stubs import StubAdapter
    return StubAdapter(framework)
