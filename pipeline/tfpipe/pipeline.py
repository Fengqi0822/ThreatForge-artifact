"""ThreatForge measurement pipeline (RQ1/RQ2), reconstructed as reproducible code.

Replaces the original repo's demo scripts (main.py, app.py, recall.py, os.py were
single-hook proof-of-concept attacks, not a measurement pipeline). Implements the four
stages of Section 4 end to end and computes every number from a live run.

  Stage 1  Identification (Sec. 4.1).
           1a lexical: hook-candidate names from the Table II cues (identify_hooks.py),
              over the pinned source -- a cross-check, optional (needs the snapshot).
           1b runtime: the hook UNIVERSE is derived by introspecting the framework's own
              callback API (e.g. BaseCallbackHandler.on_*), NOT a hand-written list, so the
              count is discovered rather than assumed. A candidate is a hook only if,
              once registered, it fires during representative execution.
  Stage 2  Probe construction (Sec. 4.2): one canary per sensitive domain, planted where a
           real app keeps it (env var, in-memory object, file, session metadata).
  Stage 3  Injection + instrumentation (Sec. 4.2): each registrable hook is a probe that
           reports, on EACH invocation and per channel, which canaries it could reach.
  Stage 4  Privilege verdict (Sec. 4.3): two separable kinds of over-privilege ---
           (a) PARAMETER over-exposure, per hook: a domain the framework HANDS the hook
               (in its args/kwargs) beyond what its role justifies. This is the clean,
               hook-specific signal.
           (b) AMBIENT reachability, framework-wide: every in-process hook can additionally
               reach secrets via the environment, the file system and live objects,
               regardless of role. Reported once, not attributed per hook (doing so would
               mis-credit cross-event leakage to whichever hook ran next).
"""
from __future__ import annotations

import csv
import json
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Protocol


class FrameworkAdapter(Protocol):
    name: str

    def functions_count(self) -> int: ...
    def lexical_candidates(self) -> set[str]: ...
    def registrable_hooks(self) -> set[str]:
        """Hook names the framework's callback API exposes (introspected, not hand-listed)."""
    def run_dynamic(self, hooks: set[str]) -> "DynamicResult":
        """Register a probe for each hook, run workflows, report channels reached."""
    def contract_domains(self, hook: str) -> set[str] | None:
        """Domains the hook's least-privilege role justifies; None if no contract is known."""


@dataclass
class DynamicResult:
    registrable: set[str]                       # hooks the probe registered (Stage 1b universe)
    invoked: set[str]                           # hooks that actually fired
    param_domains: dict[str, set[str]]          # per hook: domains in its args/kwargs (clean)
    ambient_domains: set[str]                   # framework-wide: domains reachable via env/fs/gc
    ambient_by_channel: dict[str, set[str]] = field(default_factory=dict)


@dataclass
class HookVerdict:
    hook: str
    param_observed: list[str]
    allowed: list[str]
    param_gap: list[str]                        # param_observed - allowed
    over_privileged: bool                       # parameter over-exposure (False if unassessed)
    has_contract: bool                          # False = unassessed: no role, no verdict
    is_base_aggregator: bool = False            # receives a whole event family (see adapter)


@dataclass
class FrameworkResult:
    framework: str
    n_functions: int                            # -1 if the snapshot was absent
    n_lexical_candidates: int                   # -1 if the snapshot was absent
    n_registrable_hooks: int
    n_hooks: int                                # validated: registrable AND runtime-triggered
    n_over_privileged_param: int                # assessed hooks handed a domain beyond their role
    over_privileged_pct: float                  # denominator: assessed hooks
    ambient_domains: list[str]                  # reachable by EVERY in-process hook
    hooks_without_contract: list[str]
    lexical_not_registrable: list[str]          # lexical candidates that are not callback hooks
    hooks: list[HookVerdict]
    notes: list[str] = field(default_factory=list)
    n_assessed_hooks: int = -1                  # validated hooks that have a contract


def measure(adapter: FrameworkAdapter) -> FrameworkResult:
    notes: list[str] = []

    # Stage 1a (optional cross-check): needs the pinned snapshot.
    try:
        n_functions = adapter.functions_count()
    except FileNotFoundError:
        n_functions = -1; notes.append("snapshot absent: function count skipped")
    try:
        lexical = adapter.lexical_candidates()
    except FileNotFoundError:
        lexical = set(); notes.append("snapshot absent: lexical cross-check skipped")

    # Stage 1b: hook universe from the framework's own callback API (non-circular).
    registrable = adapter.registrable_hooks()
    dyn = adapter.run_dynamic(registrable)

    validated = sorted(dyn.invoked)
    if dyn.registrable - dyn.invoked:
        notes.append("registrable but never fired: "
                     + ", ".join(sorted(dyn.registrable - dyn.invoked)))

    aggregators = getattr(adapter, "base_aggregators", lambda: set())()
    verdicts: list[HookVerdict] = []
    without_contract: list[str] = []
    for hook in validated:
        allowed = adapter.contract_domains(hook)
        has_contract = allowed is not None      # an empty-set contract is a real constraint
        observed = dyn.param_domains.get(hook, set())
        if has_contract:
            gap = observed - allowed
        else:                                   # unassessed: report what it saw, no verdict
            without_contract.append(hook); allowed = set(); gap = set()
        verdicts.append(HookVerdict(
            hook=hook, param_observed=sorted(observed), allowed=sorted(allowed),
            param_gap=sorted(gap), over_privileged=bool(gap), has_contract=has_contract,
            is_base_aggregator=hook in aggregators))

    n_over = sum(v.over_privileged for v in verdicts)
    n_assessed = sum(v.has_contract for v in verdicts)
    if without_contract:
        notes.append(f"unassessed (no contract, excluded from over-privilege): {len(without_contract)}")
    if any(v.is_base_aggregator for v in verdicts):
        conc = [v for v in verdicts if v.has_contract and not v.is_base_aggregator]
        base = [v for v in verdicts if v.has_contract and v.is_base_aggregator]
        notes.append(f"over-privileged, concrete events: {sum(v.over_privileged for v in conc)}/{len(conc)} "
                     f"assessed; base aggregators (listed separately): "
                     f"{sum(v.over_privileged for v in base)}/{len(base)} assessed "
                     f"[{', '.join(v.hook for v in base)}]")
    lexical_not_registrable = sorted(lexical - registrable) if lexical else []
    return FrameworkResult(
        framework=adapter.name,
        n_functions=n_functions,
        n_lexical_candidates=len(lexical) if lexical else -1,
        n_registrable_hooks=len(registrable),
        n_hooks=len(validated),
        n_over_privileged_param=n_over,
        over_privileged_pct=round(100.0 * n_over / n_assessed, 2) if n_assessed else 0.0,
        ambient_domains=sorted(dyn.ambient_domains),
        hooks_without_contract=without_contract,
        lexical_not_registrable=lexical_not_registrable,
        hooks=verdicts,
        notes=notes,
        n_assessed_hooks=n_assessed,
    )


def write_outputs(results: list[FrameworkResult], out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    with (out_dir / "table_v.csv").open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["Framework", "Functions", "LexicalCandidates", "RegistrableHooks",
                    "ValidatedHooks", "AssessedHooks", "ParamOverPrivileged", "ParamOverPrivPct",
                    "AmbientDomains"])
        for r in results:
            w.writerow([r.framework, r.n_functions, r.n_lexical_candidates,
                        r.n_registrable_hooks, r.n_hooks, r.n_assessed_hooks, r.n_over_privileged_param,
                        r.over_privileged_pct, "|".join(r.ambient_domains)])
    with (out_dir / "hook_verdicts.csv").open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["Framework", "Hook", "ParamObserved", "Allowed", "ParamGap",
                    "ParamOverPrivileged", "HasContract", "IsBaseAggregator"])
        for r in results:
            for v in r.hooks:
                w.writerow([r.framework, v.hook, "|".join(v.param_observed),
                            "|".join(v.allowed), "|".join(v.param_gap),
                            v.over_privileged, v.has_contract, v.is_base_aggregator])
    (out_dir / "results.json").write_text(json.dumps([asdict(r) for r in results], indent=2))


def load_results(path: Path) -> list[FrameworkResult]:
    """Read a results.json written by write_outputs."""
    out = []
    for d in json.loads(path.read_text()):
        d = dict(d); d["hooks"] = [HookVerdict(**h) for h in d.get("hooks", [])]
        out.append(FrameworkResult(**d))
    return out
