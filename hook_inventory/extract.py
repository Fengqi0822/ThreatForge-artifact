"""Static AST extraction of public functions/methods (no imports, no execution)."""
import ast, json, sys, os, re
ROOTS = {
 "LangChain": ["langchain/libs/core/langchain_core", "langchain/libs/langchain_v1/langchain"],
 "LlamaIndex": ["llama_index/llama-index-core/llama_index/core"],
 "Semantic Kernel": ["semantic-kernel/python/semantic_kernel"],
 "AutoGPT": ["AutoGPT/classic", "AutoGPT/autogpt_platform/backend/backend"],
 "CrewAI": ["crewAI/lib/crewai/src/crewai"],
}
SKIP = re.compile(r"(^|/)(tests?|testing|unit_tests|integration_tests|benchmarks?|examples?|docs?|scripts|migrations|\.venv|node_modules)(/|$)|(^|/)test_[^/]*\.py$|_test\.py$|conftest\.py$")
base = sys.argv[1]; out = sys.argv[2]
rows = []
for fw, roots in ROOTS.items():
    for r in roots:
        rp = os.path.join(base, r)
        if not os.path.isdir(rp): print("MISSING", fw, rp); continue
        for dp, dn, fn in os.walk(rp):
            rel_dp = os.path.relpath(dp, base)
            if SKIP.search(rel_dp + "/"): dn[:] = []; continue
            for f in fn:
                if not f.endswith(".py"): continue
                p = os.path.join(dp, f); rel = os.path.relpath(p, base)
                if SKIP.search(rel): continue
                try: tree = ast.parse(open(p, encoding="utf-8", errors="replace").read())
                except Exception as e: continue
                def visit(node, cls=None, bases=()):
                    for ch in ast.iter_child_nodes(node):
                        if isinstance(ch, ast.ClassDef):
                            b = tuple(ast.unparse(x) for x in ch.bases)
                            visit(ch, ch.name, b)
                        elif isinstance(ch, (ast.FunctionDef, ast.AsyncFunctionDef)):
                            if ch.name.startswith("_"): continue
                            a = ch.args
                            params = [x.arg for x in a.posonlyargs + a.args + a.kwonlyargs]
                            if a.vararg: params.append("*" + a.vararg.arg)
                            if a.kwarg: params.append("**" + a.kwarg.arg)
                            doc = (ast.get_docstring(ch) or "").strip().split("\n")[0][:200]
                            decos = [ast.unparse(d)[:60] for d in ch.decorator_list]
                            rows.append(dict(framework=fw, file=rel, module=rel.replace("/", ".")[:-3],
                                cls=cls or "", bases=",".join(bases), name=ch.name,
                                is_async=isinstance(ch, ast.AsyncFunctionDef), params=params,
                                doc=doc, decorators=decos, line=ch.lineno,
                                abstract=any("abstract" in d for d in decos)))
                visit(tree)
json.dump(rows, open(out, "w"))
from collections import Counter
print(Counter(r["framework"] for r in rows), len(rows))
