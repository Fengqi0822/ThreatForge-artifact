"""Function count + v2 lexical candidates on the LATEST upstream snapshots (and the pinned control).

Reuses, unchanged:
  * ThreatForge's statistics.py  count_functions_in_repo(root, mode="public")   (Table V functions)
  * identify_hooks.py, invoked through its CLI exactly as documented:
        python -I identify_hooks.py <root> <Framework> <out.csv>
Roots are the same as statistics.py / pipeline/tfpipe/snapshot.py (SNAPSHOT_ROOTS): whole repo,
except Semantic Kernel = python/.

Both scripts skip a file that fails ast.parse (statistics.py prints [WARN], identify_hooks.py is
silent), so this runner also records, per root, how many walked .py files the running interpreter
cannot parse; a non-zero value means the counts are lower bounds for this interpreter.

    python3 -I run_latest.py            -> v2_latest/<Framework>.csv, v2_latest/summary.json,
                                           v2_latest/run_log.txt
Pinned control (same code on the pinned commits, fetched into snapshots_latest/_pinned_control/)
goes to v2_latest/_pinned_control/ so it never touches v2/ or repro_original_*.json.
"""
from __future__ import annotations

import ast
import contextlib
import importlib.util
import io
import json
import os
import platform
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SNAP = HERE / "snapshots_latest"
STATISTICS = SNAP / "_ThreatForge_scripts" / "statistics.py"
IDENTIFY = HERE / "identify_hooks.py"

# Same roots as pipeline/tfpipe/snapshot.py SNAPSHOT_ROOTS.
ROOTS = {"LangChain": "langchain", "LlamaIndex": "llama_index", "SemanticKernel": "semantic-kernel/python",
         "AutoGPT": "Auto-GPT", "CrewAI": "crewAI"}
# Supplementary package scope (NOT the Table V scope): the package installed for the dynamic runs.
PACKAGES = {
    "pinned": {"LangChain": "langchain/libs/core", "LlamaIndex": "llama_index/llama-index-core",
               "SemanticKernel": "semantic-kernel/python/semantic_kernel", "AutoGPT": "Auto-GPT/classic/forge",
               "CrewAI": "crewAI/src/crewai"},
    "latest": {"LangChain": "langchain/libs/core", "LlamaIndex": "llama_index/llama-index-core",
               "SemanticKernel": "semantic-kernel/python/semantic_kernel", "AutoGPT": "Auto-GPT/classic/forge",
               "CrewAI": "crewAI/lib/crewai/src/crewai"},
}
# Directory / file exclusions shared by statistics.py and identify_hooks.py (for the parse audit).
_EXCLUDE = {"tests", "__pycache__", "venv", "examples", "docs", "site-packages", "build", "dist",
            ".tox", ".mypy_cache", ".pytest_cache", ".venv", "notebooks", "scripts"}


def _stats_module():
    spec = importlib.util.spec_from_file_location("tf_statistics", STATISTICS)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _parse_failures(root: Path) -> list[str]:
    bad = []
    for d, dirs, files in os.walk(root):
        dirs[:] = [x for x in dirs if x not in _EXCLUDE and not x.startswith(".")]
        for f in files:
            if not f.endswith(".py") or f.startswith("test_") or f.endswith("_test.py") or f == "conftest.py":
                continue
            p = os.path.join(d, f)
            try:
                ast.parse(open(p, encoding="utf-8", errors="ignore").read())
            except Exception as e:
                bad.append(f"{os.path.relpath(p, root)}: {type(e).__name__}: {e}")
    return bad


def _functions(stats, root: Path) -> tuple[int, int, list[str]]:
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        n, files = stats.count_functions_in_repo(str(root), mode="public")
    return n, files, [l for l in buf.getvalue().splitlines() if l.startswith("[WARN]")]


def _candidates(root: Path, fw: str, out_csv: Path) -> dict:
    cmd = [sys.executable, "-I", str(IDENTIFY), str(root), fw, str(out_csv)]
    p = subprocess.run(cmd, capture_output=True, text=True)
    import csv
    rows = list(csv.DictReader(open(out_csv))) if p.returncode == 0 else []
    cands = [r for r in rows if r["candidate"] == "1"]
    return {"command": " ".join(cmd), "returncode": p.returncode, "stdout": p.stdout.strip(),
            "stderr": p.stderr.strip()[-2000:],
            "public_functions_identify": sum(1 for r in rows if r["nested_decorated"] == "0"),
            "decorated_nested": sum(1 for r in rows if r["nested_decorated"] == "1"),
            "candidates": len(cands), "distinct_candidate_names": len({r["function"] for r in cands}),
            "on_prefixed_candidates": sum(1 for r in cands if r["on_prefix"] == "1")}


def _meta(base: Path, fw: str) -> dict:
    m = base / f"_meta_{fw}.txt"
    if m.exists():
        return dict(l.split(": ", 1) for l in m.read_text().splitlines() if ": " in l)
    d = base / ROOTS[fw].split("/")[0]
    r = lambda *a: subprocess.run(["git", "-C", str(d), *a], capture_output=True, text=True).stdout.strip()
    return {"commit": r("rev-parse", "HEAD"), "commit_date": r("log", "-1", "--format=%cI")}


def run(label: str, base: Path, outdir: Path) -> dict:
    stats = _stats_module()
    outdir.mkdir(parents=True, exist_ok=True)
    res = {}
    for fw, rel in ROOTS.items():
        root = base / rel
        if not root.is_dir():
            res[fw] = {"error": f"snapshot root missing: {root}"}
            continue
        n, files, warns = _functions(stats, root)
        bad = _parse_failures(root)
        pkg = base / PACKAGES[label][fw]
        pkg_res = None
        if pkg.is_dir():
            pn, _, _ = _functions(stats, pkg)
            pc = _candidates(pkg, fw, outdir / f"_pkg_{fw}.csv")
            pkg_res = {"path": PACKAGES[label][fw], "functions": pn, "candidates": pc["candidates"],
                       "distinct_candidate_names": pc["distinct_candidate_names"],
                       "parse_failures": len(_parse_failures(pkg))}
        res[fw] = {"root": rel, **_meta(base, fw), "functions": n, "py_files": files,
                   "statistics_warn_lines": warns, "parse_failures": len(bad), "parse_failure_files": bad[:50],
                   "identify": _candidates(root, fw, outdir / f"{fw}.csv"), "package_scope": pkg_res}
        i = res[fw]["identify"]
        print(f"[{label}] {fw:15s} functions={n:6d} candidates={i['candidates']:4d} "
              f"distinct={i['distinct_candidate_names']:4d} parse_failures={len(bad)} "
              f"identify_rc={i['returncode']} | pkg {pkg_res}")
    return res


def main() -> None:
    env = {"python": sys.version.split()[0], "executable": sys.executable, "platform": platform.platform(),
           "statistics_py": str(STATISTICS.relative_to(HERE)),
           "statistics_py_source": "https://github.com/anonymous-123741/ThreatForge @ "
           + subprocess.run(["git", "-C", str(STATISTICS.parent), "rev-parse", "HEAD"],
                            capture_output=True, text=True).stdout.strip()}
    out = {"env": env,
           "latest": run("latest", SNAP, HERE / "v2_latest"),
           "pinned_control": run("pinned", SNAP / "_pinned_control", HERE / "v2_latest" / "_pinned_control")}
    (HERE / "v2_latest" / "summary.json").write_text(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
