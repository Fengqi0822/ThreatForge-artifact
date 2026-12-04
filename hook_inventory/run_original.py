import importlib.util, sys, json, os
spec = importlib.util.spec_from_file_location("evt", sys.argv[1]); m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
base = sys.argv[2]
fws = {"LangChain": ["langchain/libs/core", "langchain/libs/langchain_v1"],
       "LlamaIndex": ["llama_index/llama-index-core"],
       "SemanticKernel": ["semantic-kernel/python/semantic_kernel"],
       "AutoGPT": ["AutoGPT/classic"],
       "AutoGPT-platform": ["AutoGPT/autogpt_platform/backend/backend"],
       "CrewAI": ["crewAI/lib/crewai/src/crewai"]}
out = {}
for fw, paths in fws.items():
    res = []
    for p in paths:
        res += m.find_event_triggers_in_repo(os.path.join(base, p), fw.split("-")[0])
    raw = len(res)
    uniq = {}
    for r in res:
        k = (r["file"], r["lineno"]); 
        if k not in uniq or r["score"] > uniq[k]["score"]: uniq[k] = r
    out[fw] = list(uniq.values())
    print(f"{fw:18s} raw={raw:4d} dedup={len(uniq):4d} distinct_names={len({r['func'] for r in uniq.values()})}")
json.dump(out, open(sys.argv[3], "w"), default=str)
