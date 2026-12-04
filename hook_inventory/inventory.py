"""Curated hook inventory from latest sources, via AST only (no imports/execution)."""
import ast, os, re, json, sys, csv
B = sys.argv[1]; OUT = sys.argv[2]
rows = []
def parse(p): return ast.parse(open(os.path.join(B,p),encoding="utf-8").read())
def methods(p, classes, pred=lambda n: not n.startswith("_")):
    t = parse(p); res=[]
    for c in ast.walk(t):
        if isinstance(c, ast.ClassDef) and c.name in classes:
            for f in c.body:
                if isinstance(f,(ast.FunctionDef,ast.AsyncFunctionDef)) and pred(f.name):
                    res.append((c.name,f.name,f.lineno,isinstance(f,ast.AsyncFunctionDef),[a.arg for a in f.args.args+f.args.kwonlyargs if a.arg!="self"]))
    return res
def classes_in(paths, base_pat):
    res=[]
    for p in paths:
        t=parse(p)
        for c in t.body:
            if isinstance(c,ast.ClassDef) and any(re.search(base_pat, ast.unparse(b)) for b in c.bases):
                res.append((p,c.name,c.lineno))
    return res
def phase(n):
    n=n.lower()
    if re.search(r"error|fail|exception|retry", n): return "error"
    if re.search(r"start|begin|before|pre_|enter|new_span|kickoff_started|_started", n): return "start"
    if re.search(r"end|finish|complete|after|post_|exit|_completed|done|result|response|output", n): return "completion"
    if re.search(r"token|stream|chunk|delta", n): return "stream"
    return "other"
def add(fw, mech, hook, loc, ph, mode, note="", component=""):
    rows.append(dict(framework=fw, mechanism=mech, hook=hook, component=component, phase=ph, mode=mode, location=loc, note=note))

# ---- LangChain: BaseCallbackHandler hierarchy (observe) ----
p="langchain/libs/core/langchain_core/callbacks/base.py"
cls=["LLMManagerMixin","ChainManagerMixin","ToolManagerMixin","RetrieverManagerMixin","CallbackManagerMixin","RunManagerMixin","BaseCallbackHandler","AsyncCallbackHandler"]
seen=set()
for c,n,l,isa,args in methods(p,cls,lambda n:n.startswith("on_")):
    if n in seen: continue
    seen.add(n)
    comp=next((k for k in ["chat_model","llm","chain","tool","retriever","agent","text","retry","custom","stream"] if k in n),"")
    add("LangChain","Callback handler (BaseCallbackHandler)",n,f"{p}:{l}",phase(n),"observe",f"async variant in AsyncCallbackHandler; params: {', '.join(args)[:80]}",comp)
# ---- LangChain v1: AgentMiddleware (control) ----
p="langchain/libs/langchain_v1/langchain/agents/middleware/types.py"
for c,n,l,isa,args in methods(p,["AgentMiddleware"],lambda n: re.match(r"(before|after|wrap)_",n) is not None):
    add("LangChain","Agent middleware (AgentMiddleware, LangChain v1)",n,f"{p}:{l}",phase(n),"control","can return state updates or wrap/replace the call; async variant a"+n,"agent" if "agent" in n else ("model" if "model" in n else "tool"))

# ---- LlamaIndex legacy callbacks ----
p="llama_index/llama-index-core/llama_index/core/callbacks/base_handler.py"
for c,n,l,isa,args in methods(p,["BaseCallbackHandler"]):
    add("LlamaIndex","Legacy callback handler (BaseCallbackHandler)",n,f"{p}:{l}",phase(n),"observe",f"params: {', '.join(args)[:80]}")
# legacy event types
p="llama_index/llama-index-core/llama_index/core/callbacks/schema.py"
t=parse(p); evs=[]
for c in ast.walk(t):
    if isinstance(c,ast.ClassDef) and c.name=="CBEventType":
        evs=[s.targets[0].id for s in c.body if isinstance(s,ast.Assign)]
add("LlamaIndex","Legacy callback event types (CBEventType)",f"{len(evs)} event types",f"{p}",
    "n/a","observe","delivered to on_event_start/on_event_end: "+", ".join(evs)[:300])
# instrumentation
pi="llama_index/llama-index-instrumentation/src/llama_index_instrumentation"
for c,n,l,isa,args in methods(f"{pi}/event_handlers/base.py",["BaseEventHandler"],lambda n:n in("handle","ahandle")):
    add("LlamaIndex","Instrumentation event handler (BaseEventHandler)",n,f"{pi}/event_handlers/base.py:{l}","per event","observe",f"receives every dispatched BaseEvent; params: {', '.join(args)}")
for c,n,l,isa,args in methods(f"{pi}/span_handlers/base.py",["BaseSpanHandler"],lambda n:n in("new_span","prepare_to_exit_span","prepare_to_drop_span")):
    add("LlamaIndex","Instrumentation span handler (BaseSpanHandler)",n,f"{pi}/span_handlers/base.py:{l}",phase(n) if n!="prepare_to_drop_span" else "error","observe",f"params: {', '.join(args)[:90]}")
ed="llama_index/llama-index-core/llama_index/core/instrumentation/events"
evc=classes_in([os.path.join(ed,f).replace(B+"/","") for f in sorted(os.listdir(os.path.join(B,ed))) if f.endswith(".py")], r"BaseEvent|Event$")
add("LlamaIndex","Instrumentation event types (BaseEvent subclasses)",f"{len(evc)} event types",ed,"n/a","observe","delivered to BaseEventHandler.handle: "+", ".join(c for _,c,_ in evc)[:400])

# ---- Semantic Kernel ----
p="semantic-kernel/python/semantic_kernel/filters/filter_types.py"
t=parse(p)
for c in ast.walk(t):
    if isinstance(c,ast.ClassDef) and c.name=="FilterTypes":
        for s in c.body:
            if isinstance(s,ast.Assign):
                n=s.targets[0].id
                add("Semantic Kernel","Kernel filter (FilterTypes, registered via kernel.add_filter / @kernel.filter)",n.lower()+"_filter",f"{p}:{s.lineno}","around","control","middleware-style: receives context and next(); can inspect and modify arguments/results","function" if "FUNCTION" in n else "prompt")
p="semantic-kernel/python/semantic_kernel/agents/runtime/core/intervention.py"
for c,n,l,isa,args in methods(p,["InterventionHandler"],lambda n:n.startswith("on_")):
    add("Semantic Kernel","Agent runtime intervention handler (InterventionHandler)",n,f"{p}:{l}",phase(n) if n!="on_send" else "start","control","can observe, modify or drop messages","agent")
for cb,ph in [("on_intermediate_message","stream"),("agent_response_callback","completion"),("streaming_agent_response_callback","stream"),("human_response_function","other")]:
    import subprocess
    hits=subprocess.run(["grep","-rln",cb,os.path.join(B,"semantic-kernel/python/semantic_kernel")],capture_output=True,text=True).stdout.split()
    add("Semantic Kernel","Agent callback parameter",cb,(hits[0].replace(B+"/","")+f" (+{len(hits)-1} files)") if hits else "",ph,"observe" if cb!="human_response_function" else "control","callable passed to agent invoke / orchestration","agent")

# ---- AutoGPT classic: component protocols ----
p="AutoGPT/classic/forge/forge/agent/protocols.py"
for c,n,l,isa,args in methods(p,["AfterParse","ExecutionFailure","AfterExecute","DirectiveProvider","CommandProvider","MessageProvider"]):
    mode="observe" if c in("AfterParse","AfterExecute","ExecutionFailure") else "provider"
    add("AutoGPT","Agent component protocol (forge)",n,f"{p}:{l}",phase(n) if mode=="observe" else "other",mode,f"defined on {c}; called by the agent loop for every registered component","agent")

# ---- CrewAI ----
ed="crewAI/lib/crewai/src/crewai/events/types"
files=[os.path.join(ed,f) for f in sorted(os.listdir(os.path.join(B,ed))) if f.endswith(".py") and f not in("__init__.py","event_bus_types.py")]
evc=classes_in(files, r"Event")
by={}
for f,c,l in evc: by.setdefault(os.path.basename(f)[:-3],[]).append(c)
for grp,cs in sorted(by.items()):
    add("CrewAI","Event bus event types (crewai_event_bus.on / BaseEventListener)",f"{grp}: {len(cs)} event types",f"{ed}/{grp}.py","n/a","observe",", ".join(cs)[:400],grp.replace("_events",""))
p="crewAI/lib/crewai/src/crewai/hooks/dispatch.py"
t=parse(p)
for c in ast.walk(t):
    if isinstance(c,ast.ClassDef) and c.name=="InterceptionPoint":
        for s in c.body:
            if isinstance(s,ast.Assign):
                n=s.targets[0].id.lower()
                add("CrewAI","Interception hook (hooks.dispatch.InterceptionPoint)",n,f"{p}:{s.lineno}",phase(n),"control","registered via hooks.register / @on; reducer can block or rewrite","model" if "model" in n else ("tool" if "tool" in n else ("step" if "step" in n else "execution")))
for n in ["before_llm_call","after_llm_call"]:
    add("CrewAI","LLM call hook (hooks.llm_hooks)",n,"crewAI/lib/crewai/src/crewai/hooks/llm_hooks.py",phase(n),"control","can block call or rewrite response","llm")
for n in ["before_tool_call","after_tool_call"]:
    add("CrewAI","Tool call hook (hooks.tool_hooks)",n,"crewAI/lib/crewai/src/crewai/hooks/tool_hooks.py",phase(n),"control","can block call or rewrite result","tool")
for n,ph in [("step_callback","completion"),("task_callback","completion")]:
    add("CrewAI","Crew/Agent callback parameter",n,"crewAI/lib/crewai/src/crewai/crew.py",ph,"observe","callable invoked after each agent step / task", "agent" if n.startswith("step") else "task")
for n in ["before_kickoff","after_kickoff"]:
    add("CrewAI","Crew lifecycle decorator (project.annotations)",n,"crewAI/lib/crewai/src/crewai/project/annotations.py",phase(n),"control","decorated method runs before/after crew kickoff; can modify inputs/outputs","crew")
p="crewAI/lib/crewai/src/crewai/llms/hooks/base.py"
for c,n,l,isa,args in methods(p,["BaseInterceptor"],lambda n:n.startswith("on_")):
    add("CrewAI","HTTP transport interceptor (BaseInterceptor)",n,f"{p}:{l}",phase("before" if "out" in n else "after"),"control","sees raw outbound/inbound LLM HTTP traffic, including headers","llm")
with open(OUT,"w",newline="") as f:
    w=csv.DictWriter(f,fieldnames=list(rows[0].keys())); w.writeheader(); w.writerows(rows)
from collections import Counter
print(len(rows)); print(Counter((r["framework"],r["mode"]) for r in rows))
