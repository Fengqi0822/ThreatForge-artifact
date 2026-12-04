"""Locate the pinned framework snapshots and reuse the paper's own counting code.

The pipeline measures the exact commits pinned as submodules in the ThreatForge repo.
Set THREATFORGE_SNAPSHOTS to the directory that holds full checkouts of those commits,
one subdirectory per framework using the same root names as statistics.py:

    langchain/  llama_index/  semantic-kernel/python/  Auto-GPT/  crewAI/

Function counting is delegated to the paper's own statistics.py so the pipeline reports
the same metric, and hook-candidate identification to identify_hooks.py.
"""
from __future__ import annotations

import importlib.util
import os
from pathlib import Path

SNAPSHOT_ROOTS = {
    "LangChain": "langchain",
    "LlamaIndex": "llama_index",
    "SemanticKernel": "semantic-kernel/python",
    "AutoGPT": "Auto-GPT",
    "CrewAI": "crewAI",
}

PINNED_COMMITS = {
    "LangChain": "4e39c164bb55ba5f877beb555a1797fc55c31baa",      # langchain-core 0.3.75, 2025-09-05
    "LlamaIndex": "4ff728f0e48131a12c3dc13c8f4b5522adfd1636",     # 2025-09-06
    "SemanticKernel": "0ec81c8a14cee73e543a4a93f76526fd5ca7ab4a",  # 2025-09-05
    "AutoGPT": "b97f097c9dbf901de8bfbf3350aee2a6598a0ad0",        # classic agpt 0.5.0, 2025-09-05
    "CrewAI": "1a96ed7b001935059b06770c25e76f5fd548c8ca",         # 2025-09-05
}


def _load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _tf_repo() -> Path:
    """Directory of the original ThreatForge scripts (statistics.py)."""
    p = os.environ.get("THREATFORGE_REPO")
    if p:
        return Path(p)
    # default: a sibling clone
    here = Path(__file__).resolve()
    for cand in (here.parents[2] / "ThreatForge", here.parents[3] / "src_tf" / "tf"):
        if (cand / "statistics.py").exists():
            return cand
    raise FileNotFoundError("Set THREATFORGE_REPO to the dir containing statistics.py")


def _identify_script() -> Path:
    p = os.environ.get("IDENTIFY_SCRIPT")
    if p:
        return Path(p)
    here = Path(__file__).resolve()
    for cand in (here.parents[2] / "identification" / "identify_hooks.py",
                 here.parents[3] / "scripts" / "identify_hooks.py"):
        if cand.exists():
            return cand
    raise FileNotFoundError("Set IDENTIFY_SCRIPT to the path of identify_hooks.py")


def snapshot_path(framework: str) -> Path:
    root = os.environ.get("THREATFORGE_SNAPSHOTS")
    if not root:
        raise FileNotFoundError("Set THREATFORGE_SNAPSHOTS to the dir of pinned checkouts")
    return Path(root) / SNAPSHOT_ROOTS[framework]


def count_functions(framework: str) -> int:
    stats = _load(_tf_repo() / "statistics.py", "tf_statistics")
    n, _ = stats.count_functions_in_repo(str(snapshot_path(framework)), mode="public")
    return n


def lexical_candidates(framework: str) -> set[str]:
    ident = _load(_identify_script(), "tf_identify")
    rows = ident.analyse(str(snapshot_path(framework)), framework)
    return {r["function"] for r in rows if r["candidate"]}
