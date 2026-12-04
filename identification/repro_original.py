"""Run ThreatForge's original statistics.py and event-trigger.py on pinned snapshots."""
import importlib.util, sys, os, json
def load(p, n):
    s = importlib.util.spec_from_file_location(n, p); m = importlib.util.module_from_spec(s); s.loader.exec_module(m); return m
tf = sys.argv[1]; base = sys.argv[2]; fws = sys.argv[3].split(",")
st = load(os.path.join(tf, "statistics.py"), "stats"); ev = load(os.path.join(tf, "event-trigger.py"), "evt")
paths = {"LangChain": "langchain", "LlamaIndex": "llama_index", "SemanticKernel": "semantic-kernel/python",
         "AutoGPT": "Auto-GPT", "CrewAI": "crewAI"}
out = {}
for fw in fws:
    p = os.path.join(base, paths[fw])
    pub, _ = st.count_functions_in_repo(p, mode="public")
    ext, _ = st.count_functions_in_repo(p, mode="extension_points")
    res = ev.find_event_triggers_in_repo(p, fw)
    uniq = {(r["file"], r["lineno"]): r for r in res}
    names = sorted({r["func"] for r in uniq.values()})
    out[fw] = dict(public=pub, extension_points=ext, triggers_raw=len(res), triggers_dedup=len(uniq),
                   distinct_names=len(names), names=names)
    print(f"{fw:15s} public={pub:6d} ext_points={ext:5d} on_-candidates raw={len(res):5d} dedup={len(uniq):5d} distinct_names={len(names):4d}")
json.dump(out, open(sys.argv[4], "w"), indent=1)
