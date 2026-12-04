"""ThreatForge hook identification, v2 (lexical stage, Section 4.1 / Table II).

Differences from event-trigger.py (v1)
  * Implements the four cue categories of Table II instead of an `on_`-prefix rule:
      lifecycle      : start, end, error, event, run  (+ the `on_` prefix, Sec. 4.1)
      observability  : log, trace, monitor, callback, handler
      component      : tool, agent, chain, memory, prompt
      callback role  : callback, handler, listener, hook
  * Matches whole identifier tokens (snake_case and CamelCase are split), so `run` does not
    match `truncate` and `end` does not match `append`.
  * Operational criterion (Sec. 4.1): a function is a candidate when its NAME carries a
    lifecycle cue AND it has an observability or callback-role cue (in its name, class,
    base classes, module path, decorators or docstring). Component cues are recorded as
    event-specific context and counted in the score, not required.
  * Each function is recorded once (v1 recorded every class method twice).
  * Nested functions are included only when decorated (event-bus listeners such as
    `@crewai_event_bus.on(...)` are defined inside a setup method).
  * Same file/directory exclusions as statistics.py, so the candidate pool is the same set of
    public functions that Table 5 counts.

Runtime validation (registering each candidate and checking that it is invoked) is a separate
step and is NOT done here: the output is the lexical candidate set.

Usage
  python -I identify_hooks.py <repo_root> <Framework> <out.csv> [--v1-script path/to/event-trigger.py]
"""
from __future__ import annotations

import ast
import csv
import os
import re
import sys

EXCLUDE_DIRS = {"tests", "__pycache__", "venv", "examples", "docs", "site-packages", "build", "dist",
                ".tox", ".mypy_cache", ".pytest_cache", ".venv", "notebooks", "scripts"}

LIFECYCLE = {"start", "end", "error", "event", "run"}
OBSERVABILITY = {"log", "trace", "monitor", "callback", "handler"}
COMPONENT = {"tool", "agent", "chain", "memory", "prompt"}
CALLBACK_ROLE = {"callback", "handler", "listener", "hook"}
PROPERTY_DECOS = {"property", "cached_property", "functools.cached_property"}

_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")


def tokens(s: str) -> set[str]:
    out = set()
    for part in re.split(r"[^A-Za-z0-9]+", s or ""):
        for t in _CAMEL.split(part):
            if t:
                t = t.lower()
                out.add(t)
                if t.endswith("s") and len(t) > 3:      # handlers -> handler, events -> event
                    out.add(t[:-1])
    return out


def deco_names(fn) -> list[str]:
    names = []
    for d in fn.decorator_list:
        node = d.func if isinstance(d, ast.Call) else d
        try:
            names.append(ast.unparse(node))
        except Exception:
            pass
    return names


def analyse(repo: str, framework: str) -> list[dict]:
    rows = []
    for root, dirs, files in os.walk(repo):
        dirs[:] = [d for d in dirs if d not in EXCLUDE_DIRS and not d.startswith(".")]
        for f in files:
            if not f.endswith(".py") or f.startswith("test_") or f.endswith("_test.py") or f == "conftest.py":
                continue
            path = os.path.join(root, f)
            rel = os.path.relpath(path, repo)
            try:
                tree = ast.parse(open(path, encoding="utf-8", errors="ignore").read())
            except Exception:
                continue
            mod_tok = tokens(rel.replace(".py", ""))

            def visit(node, cls=None, bases=(), in_func=False):
                for ch in ast.iter_child_nodes(node):
                    if isinstance(ch, ast.ClassDef):
                        visit(ch, ch.name, tuple(ast.unparse(b) for b in ch.bases), in_func)
                    elif isinstance(ch, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        decos = deco_names(ch)
                        name = ch.name
                        public = not name.startswith("_")
                        is_prop = any(d.split(".")[-1] in {"property", "cached_property"} for d in decos)
                        if public and not is_prop and (not in_func or decos):
                            rows.append(score(framework, rel, cls, bases, ch, decos, mod_tok, in_func))
                        visit(ch, cls, bases, True)
                    else:                       # if TYPE_CHECKING:, try:, with: ... blocks
                        visit(ch, cls, bases, in_func)
            visit(tree)
    return rows


def score(framework, rel, cls, bases, fn, decos, mod_tok, nested) -> dict:
    name = fn.name
    name_tok = tokens(name)
    cls_tok = tokens(cls or "") | set().union(*(tokens(b) for b in bases)) if bases else tokens(cls or "")
    deco_tok = set().union(*(tokens(d) for d in decos)) if decos else set()
    doc = (ast.get_docstring(fn) or "").split("\n\n")[0]
    doc_tok = tokens(doc)
    params = [a.arg for a in fn.args.posonlyargs + fn.args.args + fn.args.kwonlyargs if a.arg not in ("self", "cls")]
    param_tok = set().union(*(tokens(p) for p in params)) if params else set()

    lifecycle = bool(name_tok & LIFECYCLE) or name.startswith("on_")
    observability = bool((name_tok | doc_tok | cls_tok) & OBSERVABILITY)
    role = bool((cls_tok | mod_tok | deco_tok | name_tok) & CALLBACK_ROLE)
    component = bool((name_tok | param_tok | doc_tok) & COMPONENT)
    candidate = lifecycle and (observability or role)
    return {
        "framework": framework, "file": rel, "class": cls or "", "function": name, "line": fn.lineno,
        "nested_decorated": int(nested), "is_async": int(isinstance(fn, ast.AsyncFunctionDef)),
        "lifecycle_cue": int(lifecycle), "observability_cue": int(observability),
        "callback_role_cue": int(role), "component_cue": int(component),
        "score": int(lifecycle) + int(observability) + int(role) + int(component),
        "candidate": int(candidate), "on_prefix": int(name.startswith("on_")),
        "params": ",".join(params)[:120], "decorators": ";".join(decos)[:120], "doc": doc.replace("\n", " ")[:160],
    }


def main():
    repo, fw, out = sys.argv[1:4]
    rows = analyse(repo, fw)
    with open(out, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0])); w.writeheader(); w.writerows(rows)
    pool = [r for r in rows if not r["nested_decorated"]]
    cands = [r for r in rows if r["candidate"]]
    print(f"{fw}: public functions={len(pool)} (+{len(rows)-len(pool)} decorated nested), "
          f"candidates={len(cands)}, distinct candidate names={len({r['function'] for r in cands})}, "
          f"of which on_-prefixed={sum(r['on_prefix'] for r in cands)}")


if __name__ == "__main__":
    main()
