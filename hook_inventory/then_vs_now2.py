import csv, subprocess, re, sys, os, glob
S=sys.argv[1]; INV=sys.argv[2]; OUT=sys.argv[3]
root={"LangChain":"langchain","LlamaIndex":"llama_index","Semantic Kernel":"semantic-kernel","AutoGPT":"AutoGPT","CrewAI":"crewAI"}
def grep(fw,pat):
    r=subprocess.run(["grep","-rlE",pat,"--include=*.py",os.path.join(S,root[fw])],capture_output=True,text=True)
    return [x for x in r.stdout.split() if "/tests/" not in x]
def count_events(fw, mod, mech):
    d=os.path.join(S,root[fw])
    if fw=="CrewAI":
        fs=[f for f in glob.glob(d+"/**/events/types/"+mod+".py",recursive=True)]
        return sum(len(re.findall(r"^class \w+\(.*Event.*\):",open(f).read(),re.M)) for f in fs), bool(fs)
    if "CBEventType" in mech:
        fs=grep(fw,"class CBEventType"); 
        if not fs: return 0,False
        blk=open(fs[0]).read().split("class CBEventType")[1].split("\nclass ")[0]
        return len(re.findall(r"^\s+[A-Z_]+ = ",blk,re.M)),True
    fs=[f for f in glob.glob(d+"/**/instrumentation/events/*.py",recursive=True)]
    return sum(len(re.findall(r"^class \w+\(.*Event.*\):",open(f).read(),re.M)) for f in fs), bool(fs)
rows=list(csv.DictReader(open(INV)))
for r in rows:
    fw=r["framework"]; h=r["hook"]; mech=r["mechanism"]
    if "event types" in h:
        mod=os.path.basename(r["location"]).replace(".py","")
        n,ok=count_events(fw,mod,mech)
        now=int(h.split(":")[-1].split()[0]) if ":" in h else int(h.split()[0])
        r["in_2025_10_snapshot"]=f"yes ({n} then -> {now} now)" if ok else f"no (module absent; {now} now)"
        continue
    name=h.split()[0]
    if mech.startswith("Kernel filter"): pat=name.replace("_filter","").upper()+r"\s*="
    elif mech.startswith("Interception hook"): pat=name.upper()+r"\s*="
    elif "parameter" in mech or "decorator" in mech: pat=r"\b"+name+r"\b"
    else: pat=r"def "+name+r"\b"
    r["in_2025_10_snapshot"]="yes" if grep(fw,pat) else "no (new)"
with open(OUT,"w",newline="") as f:
    w=csv.DictWriter(f,fieldnames=list(rows[0].keys())); w.writeheader(); w.writerows(rows)
for r in rows:
    if r["in_2025_10_snapshot"]!="yes": print(f'{r["framework"]:15s} {r["hook"][:42]:42s} {r["in_2025_10_snapshot"]}')
