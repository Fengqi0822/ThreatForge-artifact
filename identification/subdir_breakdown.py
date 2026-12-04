"""Per-subdirectory statistics.py public-function counts for the latest and pinned snapshots.

For each framework, counts every top-level directory of a chosen level of the scanned root
(LangChain: libs/, CrewAI latest: lib/, otherwise the root itself), skipping the directories
statistics.py excludes. Files directly in that level are not included.

    python3 -I subdir_breakdown.py   -> v2_latest/subdir_breakdown.json
"""
import importlib.util
import json
import os
from pathlib import Path

HERE = Path(__file__).resolve().parent
SNAP = HERE / "snapshots_latest"
spec = importlib.util.spec_from_file_location("st", SNAP / "_ThreatForge_scripts" / "statistics.py")
st = importlib.util.module_from_spec(spec); spec.loader.exec_module(st)
LEVEL = {"LangChain": ("langchain/libs", "langchain/libs"), "LlamaIndex": ("llama_index", "llama_index"),
         "SemanticKernel": ("semantic-kernel/python", "semantic-kernel/python"),
         "AutoGPT": ("Auto-GPT", "Auto-GPT"), "CrewAI": ("crewAI", "crewAI/lib")}
out = {}
for fw, (pin, lat) in LEVEL.items():
    out[fw] = {}
    for label, base, rel in (("pinned", SNAP / "_pinned_control", pin), ("latest", SNAP, lat)):
        root = base / rel
        counts = {d: st.count_functions_in_repo(str(root / d), mode="public")[0]
                  for d in sorted(os.listdir(root))
                  if (root / d).is_dir() and d not in st.EXCLUDE_DIRS_DEFAULT and not d.startswith(".")}
        out[fw][label] = {"root": rel, "counts": counts}
(HERE / "v2_latest" / "subdir_breakdown.json").write_text(json.dumps(out, indent=1))
print(json.dumps(out))
