# ThreatForge measurement pipeline (reconstructed)

A clean, reproducible implementation of the paper's RQ1/RQ2 measurement, replacing the
original repo's demo scripts (`main.py`, `app.py`, `recall.py`, `os.py` were single-hook
proof-of-concept attacks, not a pipeline). It runs the four stages of Section 4 end to end
and **computes every number from a live run — nothing is copied from the paper.**

```
tfpipe/
  pipeline.py            stage orchestration + over-privilege verdict (framework-agnostic)
  snapshot.py            locate pinned checkouts; reuse statistics.py and identify_hooks.py
  adapters/
    langchain_adapter.py LangChain, fully implemented (langchain-core only, no network)
    stubs.py             LlamaIndex / SemanticKernel / AutoGPT / CrewAI (static only)
run.py                   CLI driver -> results/table_v.csv, hook_verdicts.csv, results.json
```

## Stages
1. **Identification (Sec. 4.1).**
   - *1a lexical* (optional cross-check, needs the snapshot): hook-candidate names from the
     Table II cues, via `identify_hooks.py`.
   - *1b runtime*: the hook **universe is derived by introspecting the framework's own
     callback API** (for LangChain, the `on_*` methods of `BaseCallbackHandler` /
     `AsyncCallbackHandler`) — **not** a hand-written list, so the count is discovered, not
     assumed. A candidate is a hook only if, once registered, it fires during execution.
2. **Probe construction (Sec. 4.2).** One UUID canary per sensitive domain (API key, prompt,
   LLM output, device/file, session), planted where a real app keeps it.
3. **Injection + instrumentation (Sec. 4.2).** Each registrable hook is a probe that, on
   every invocation, reports **per channel** which canaries it could reach.
4. **Privilege verdict (Sec. 4.3).** Two separable kinds of over-privilege:
   - **Parameter over-exposure (per hook):** a domain the framework *hands* the hook in its
     own args/kwargs beyond what its role allows. This is the clean, hook-specific signal
     and drives `ParamOverPrivileged`.
   - **Ambient reachability (framework-wide):** every in-process hook can additionally reach
     secrets through the environment, the file system and live objects, regardless of role.
     Reported once (`AmbientDomains`), **not** attributed per hook — doing so would
     mis-credit a canary left in memory by an earlier event to whichever hook ran next.

The least-privilege contract (`hookguard.contracts`) is used **only** as the Stage-4 oracle.
A validated hook with no contract entry is listed (`hooks_without_contract`), not dropped.

## What runs where
- **Static stages (function count, lexical candidates)** need the pinned snapshots and
  Python ≥ 3.10.
- **Dynamic stages** exercise the framework's real callback machinery, so they need it
  installed. **LangChain runs on `langchain-core` alone** (fake LLMs, no API key, no
  network), reusing the HookGuard harness. Without the snapshots the static columns print
  `-1` and the dynamic measurement still runs. The other four frameworks are static-only
  until their adapter is written (`stubs.py` documents what each needs).

## Setup
```bash
# For the LangChain dynamic run, use the hookguard venv (has langchain-core 0.3.75):
source ../hookguard/.venv/bin/activate
export HOOKGUARD_ROOT="$(cd ../hookguard && pwd)"
export PYTHONPATH="$HOOKGUARD_ROOT:$PYTHONPATH"

# Optional, to also fill the static columns and the lexical cross-check:
export THREATFORGE_SNAPSHOTS=/path/to/snapshots     # dirs: langchain/ llama_index/ ...
export THREATFORGE_REPO=/path/to/ThreatForge        # dir with statistics.py
export IDENTIFY_SCRIPT=/path/to/identification/identify_hooks.py

python run.py LangChain        # dynamic run (static columns -1 if snapshots absent)
python run.py --static-only    # all five, static columns only
```

## Reproducibility notes
- **Hook universe is derived, not asserted.** For LangChain at the pinned commit the
  callback API exposes 19 `on_*` hooks; the pipeline can register and validate those, and
  reports how many fired. It **cannot** produce the paper's Table V count of 31 — that count
  is not mechanically derivable from this commit's callback API, and the pipeline makes the
  real figure explicit rather than matching the paper.
- **Over-privilege is decided by the canary test, per hook, on the parameter channel**, so
  `hook_verdicts.csv` shows exactly which domain each over-privileged hook is handed beyond
  its role. Ambient reachability is reported separately so it is not conflated with it.
- **Function-count reproduction** was checked in our analysis environment against the pinned
  commits (evidence in `../identification/repro_original_*.json`): LangChain 2,316, Semantic
  Kernel 2,373, AutoGPT 2,286, CrewAI 773 reproduce; **LlamaIndex gives 6,124, not the
  paper's 2,180**. These numbers need the snapshots to re-verify on another machine — the
  README does not claim they reproduce without the pinned source present.
- Cross-check against HookGuard's per-hook baseline in `../hookguard/results/security_run*.csv`,
  which measures the same LangChain hooks through the mediator. Every `ParamGap` is a subset
  of that baseline's gap; the baseline additionally marks hooks over-privileged through the
  ambient channel, which the pipeline reports once under `AmbientDomains`.

### Measurement caveats
- **Only the test harness's own artifact is redacted.** `FakeListLLM`/`FakeListChatModel`
  store their scripted completion under the `responses` key, which serializes into the *start*
  hooks' model config; leaving it in would spuriously credit `on_llm_start`/`on_chat_model_start`
  with `llm_output` a real model would not hand them. The pipeline drops only the `responses`
  key and **still scans** `serialized`/`invocation_params`/`options` — those fields can carry
  real secrets (e.g. an API key in model kwargs), which is genuine over-privilege and is
  counted against a real provider.
- **Ambient `session` is under-counted.** The GC walk does not reach the in-memory session
  canary, so `AmbientDomains` may omit `session`; its leakage is unproven, not shown absent.
  Session over-exposure through the `metadata` parameter is still captured per hook.
