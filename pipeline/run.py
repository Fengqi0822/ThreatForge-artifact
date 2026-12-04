#!/usr/bin/env python3
"""Run the ThreatForge measurement pipeline and write a Table-V-style report.

Static stages run for every framework from the pinned snapshots. Dynamic stages run for
the frameworks whose adapter is implemented (LangChain today); others report static
metrics with dynamic columns left blank rather than fabricated.

Environment:
  THREATFORGE_SNAPSHOTS  dir of full checkouts at the pinned commits (one per framework)
  THREATFORGE_REPO       dir containing the original statistics.py
  IDENTIFY_SCRIPT        path to identify_hooks.py           (optional; auto-detected)
  HOOKGUARD_ROOT         dir containing the hookguard package (optional; auto-detected)

Usage:
  python run.py                      # all five
  python run.py LangChain            # one or more by name
  python run.py --static-only        # skip dynamic stages
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from tfpipe.pipeline import (FrameworkResult, load_results, measure, write_outputs)
from tfpipe.snapshot import SNAPSHOT_ROOTS
from tfpipe.adapters import get_adapter

OUT = Path(__file__).resolve().parent / "results"


def static_only_result(adapter) -> FrameworkResult:
    def _try(fn, default):
        try:
            return fn()
        except (FileNotFoundError, NotImplementedError, ImportError):
            return default
    return FrameworkResult(
        framework=adapter.name,
        n_functions=_try(adapter.functions_count, -1),
        n_lexical_candidates=len(_try(adapter.lexical_candidates, set()) or []) or -1,
        n_registrable_hooks=len(_try(adapter.registrable_hooks, set()) or []),
        n_hooks=-1, n_over_privileged_param=-1, over_privileged_pct=-1.0,
        ambient_domains=[], hooks_without_contract=[], lexical_not_registrable=[],
        hooks=[], notes=["static-only"])


def main(argv: list[str]) -> int:
    static_only = "--static-only" in argv
    names = [a for a in argv if not a.startswith("--")] or list(SNAPSHOT_ROOTS)
    results: list[FrameworkResult] = []
    for fw in names:
        adapter = get_adapter(fw)
        try:
            r = static_only_result(adapter) if static_only else measure(adapter)
            print(f"{fw:15s} functions={r.n_functions:6d} lexical={r.n_lexical_candidates:4d} "
                  f"registrable={r.n_registrable_hooks:3d} validated={r.n_hooks:3d} "
                  f"assessed={r.n_assessed_hooks:3d} "
                  f"param_over_priv={r.n_over_privileged_param:3d} ({r.over_privileged_pct}%) "
                  f"ambient={'|'.join(r.ambient_domains) or '-'}")
            for n in r.notes:
                print(f"{'':15s}  note: {n}")
        except NotImplementedError as e:
            r = static_only_result(adapter)
            print(f"{fw:15s} functions={r.n_functions:6d} lexical={r.n_lexical_candidates:4d} "
                  f"[dynamic skipped: {e}]")
        results.append(r)
        write_outputs([r], OUT / fw)            # per framework: results/<framework>/
        print(f"{'':15s}  wrote {OUT / fw}/")
    # Top level = merge of every per-framework dir, so single-framework runs do not clobber others.
    merged = [x for d in sorted(OUT.iterdir()) if (d / "results.json").is_file()
              for x in load_results(d / "results.json")]
    write_outputs(merged, OUT)
    print(f"\nWrote merged {OUT}/table_v.csv, hook_verdicts.csv, results.json "
          f"({', '.join(x.framework for x in merged)})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
