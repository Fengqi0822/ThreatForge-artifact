# ThreatForge

Code and data for **Breaking the Chain: Discovering Over-privilege Risks in Function-Orchestrated
Workflows of LLM-Integrated Frameworks** (ASIA CCS 2027 submission).

ThreatForge is a static–dynamic analysis methodology that identifies monitoring hook functions in
LLM-integrated frameworks (LIFs) and tests whether each hook can reach data beyond its role.
HookGuard is the accompanying least-privilege mediation prototype for LangChain hooks.

Every number in this repository was produced by a script and result file kept here. Where the
paper's numbers cannot be regenerated from this repository, the section
[What does not reproduce](#what-does-not-reproduce-from-this-repository) says so.

## Scope

The paper's per-framework analysis covers four LIFs: **LangChain, LlamaIndex, Semantic Kernel and
CrewAI**. AutoGPT was one of five frameworks originally studied (it contributes to the 1,000-function
benchmark and the overhead figure; see the benchmark-scope note in Section 5.1 of the paper). Its
adapter stub and static tables are kept for transparency but are not part of the per-framework
analysis.

| Framework | Commit analysed | Root scanned |
|---|---|---|
| LangChain | `4e39c16` (langchain-core 0.3.75, 2025-09-05) | `langchain` |
| LlamaIndex | `4ff728f` | `llama_index` |
| Semantic Kernel | `0ec81c8` | `semantic-kernel/python` |
| CrewAI | `1a96ed7` | `crewAI` |
| AutoGPT (not in the per-framework analysis) | `b97f097` | `Auto-GPT` |

The framework sources are the submodule-style pointers at the repository root; they are not copied
into this repository.

## Layout

| Path | Paper section | Contents |
|---|---|---|
| `identification/` | 4.1 | `identify_hooks.py` (lexical stage, Table II cues), a re-run of the original counting on the pinned commits, and the latest-vs-pinned comparison. Start with `identification/README.md`. |
| `pipeline/` | 4, 5 | Reconstructed measurement pipeline: identify, runtime-validate, probe, privilege verdict. Output in `pipeline/results/` (`REPRODUCTION.md` first). |
| `hookguard/` | 6.1 | HookGuard prototype and its security, overhead and compatibility evaluation. Output in `hookguard/results/` (`SUMMARY.md` first). |
| `hook_inventory/` | Table V context | Static re-collection of hooks at the pinned commits versus current main branches. |
| `main.py`, `app.py`, `recall.py`, `os.py`, `statistics.py`, `event-trigger.py`, … | — | Original single-hook demo scripts, kept unchanged. `pipeline/` replaces them as the measurement code. Note that `os.py` and `statistics.py` shadow standard-library modules if this directory is on `sys.path`; run the code in the subdirectories from inside them. |

## What reproduces here

- **Function counts** (Table V, functions column) at the pinned commits: LangChain 2,316, Semantic
  Kernel 2,373 and CrewAI 773 match the paper (AutoGPT 2,286 also matches). **LlamaIndex does not:**
  the pinned commit gives 6,124, not the paper's 2,180, and no subdirectory set gives 2,180
  (`identification/README.md`). Re-checking needs the pinned source checkouts.
- **LangChain hook identification and over-privilege**, end to end, on `langchain-core` 0.3.75
  (`pipeline/results/REPRODUCTION.md`): the callback API exposes **19** hooks, all 19 fire at
  runtime, and **8** are over-privileged on the parameter channel (handed a sensitive domain beyond
  their role).
- **HookGuard** on the same 19 hooks (`hookguard/results/SUMMARY.md`, 2 identical runs): all 19 are
  critically over-privileged at baseline; behind mediation plus the macOS sandbox, 0 are, and 2
  remain over-privileged on prompt only. Mediation adds about 0.16 ms at p50 per chain invocation
  on a fake-LLM chain (0.168 ms direct, 0.335 ms mediated with sandbox); the overhead relative to a
  real provider call was not measured.

## What does not reproduce from this repository

- **The 220-payload probe library and the 1,000-function annotated benchmark** behind the
  identification accuracy and contract-inference accuracy in Section 5. They are not included.
  The HookGuard evaluation uses a compact stand-in probe set (arguments, environment, a canary
  file, a garbage-collector walk; `hookguard/eval/probe_hook.py`).
- **The paper's hook counts and over-privilege counts in Table V** (31 / 34 / 22 / 38 hooks and
  18 / 14 / 9 / 11 over-privileged for LangChain / LlamaIndex / Semantic Kernel / CrewAI). At the
  pinned LangChain commit the callback API exposes 19 hooks, not 31; this repository reproduces 19.
  The 18 over-privileged LangChain hooks could not be recovered, so the HookGuard evaluation covers
  all 19 hooks and is not shown to be a superset of the paper's 18.
- **Dynamic measurement for LlamaIndex, Semantic Kernel and CrewAI.** Their adapters are
  static-only (`pipeline/tfpipe/adapters/stubs.py` documents what each needs).
- **Python version.** The runs here used Python 3.13.5 on macOS (Apple M5), not the Python 3.12
  stated in the paper; transitive dependencies are what pip resolved on 2026-12-01
  (`hookguard/results/env.txt`).

## Quick start

```bash
cd hookguard
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt            # langchain-core==0.3.75
python -m eval.selftest_sandbox            # run first: shows what the sandbox enforces on this machine
python -m eval.run_security                # D1: security
python -m eval.run_overhead --n 1000       # D2: overhead
python -m eval.run_compat                  # D3: compatibility
```

The LangChain pipeline run reuses the HookGuard harness and its venv (see `pipeline/README.md` for
the environment variables that also enable the static columns):

```bash
cd ../pipeline                             # with the hookguard venv still active
export HOOKGUARD_ROOT="$(cd ../hookguard && pwd)"
export PYTHONPATH="$HOOKGUARD_ROOT:$PYTHONPATH"
python run.py LangChain
```

HookGuard's sandbox uses `sandbox-exec` on macOS and `bwrap` on Linux; without either it falls back
to process and environment isolation only, which does not block file reads. Port 8002 must be free
(override with `HOOKGUARD_PORT`).

## Notes on the data

- Credential-looking strings in `hookguard/results/` (`sk-canary-…`, `lsv2_pt_harness-provisioned-key`,
  `pk-lf-harness-provisioned`) are synthetic canaries planted by the test harness, not real keys.
- Absolute paths in the logs were replaced with `<REPO_ROOT>` and `<HOME>`; no result values were
  changed.
- Results from earlier contract revisions are archived in `hookguard/results/pre_*` directories; the
  security results are identical row for row to the final runs (see `SUMMARY.md`).
