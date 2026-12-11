# ThreatForge

Artifact for the anonymous ASIA CCS 2027 submission **Breaking the Chain: Discovering
Over-privilege Risks in Function-Orchestrated Workflows of LLM-Integrated Frameworks**.

ThreatForge (paper Sections 4–5) identifies monitoring hook functions in LLM-integrated
frameworks (LIFs) and tests whether each one can reach sensitive data beyond its observability
role. HookGuard (Section 6) is the accompanying least-privilege mediation prototype for
LangChain.

Every number in this repository was produced by a script and a result file kept here. Where a
number in the paper cannot be regenerated from this repository,
[What does not reproduce](#what-does-not-reproduce-from-this-repository) says so.

## Scope

The paper analyses four LIFs at pinned commits. The framework sources are not included; the
table states which commit and package version each run used.

| Framework | Commit analysed | Package version in the dynamic runs | Root scanned |
|---|---|---|---|
| LangChain | `4e39c16` (2025-09-05) | `langchain-core` 0.3.75 | `langchain` |
| LlamaIndex | `4ff728f` (2025-09-06) | `llama-index-core` 0.13.6 | `llama_index` |
| Semantic Kernel | `0ec81c8` (2025-09-05) | `semantic-kernel` 1.36.2 | `semantic-kernel/python` |
| CrewAI | `1a96ed7` (2025-09-05) | `crewai` 0.177.0 | `crewAI` |

The repository also keeps an AutoGPT adapter and its outputs (`pipeline/results/AutoGPT/`, the
AutoGPT rows of `pipeline/results/*.csv`, `identification/*/AutoGPT.csv`) from an earlier
five-framework version of the study. **AutoGPT is not part of the paper**: it is in neither the
per-framework analysis nor the annotated benchmark.

## Layout

| Path | Paper | Contents |
|---|---|---|
| `identification/` | §4.1, Table 3, Table 6 (functions) | `identify_hooks.py` (lexical stage, Table 3 cues), a re-run of the function counting on the pinned commits, and a latest-vs-pinned comparison. Start with `identification/README.md`. |
| `pipeline/` | §4.2, §10 | Reconstructed measurement pipeline with dynamic adapters for all four LIFs: identify, runtime-validate, probe, privilege verdict. Output in `pipeline/results/`. |
| `hookguard/` | §6, Tables 8–9, App. C (Table 10) | HookGuard (`hookguard/hookguard/`), its security, overhead and compatibility harnesses (`hookguard/eval/`) and results (`hookguard/results/`; read `SUMMARY.md` first, `real_handlers.md` for Appendix C). |
| `hook_inventory/` | Table 4 | Static re-collection of monitoring hook functions at the pinned commits versus current main branches; `hook_inventory_v2.csv` holds the mechanism column of Table 4. |

## What reproduces here

**Function counts** (Table 6, "Extracted functions") at the pinned commits:
LangChain 2,316, Semantic Kernel 2,373 and CrewAI 773 match the paper. **LlamaIndex does not**:
the pinned commit gives 6,124 instead of 2,180, and no subdirectory set gives 2,180
(`identification/README.md`).

**Re-run of the measurement pipeline on all four LIFs** (fake models, no network;
`pipeline/results/table_v.csv`, `hook_verdicts.csv`, per-framework `versions.txt`):

| Framework | Registrable | Fire at runtime | With inferred contract | Over-privileged (parameter channel) |
|---|---|---|---|---|
| LangChain | 19 | 19 | 19 | 8 (42.11%) |
| LlamaIndex | 52 | 25 | 23 | 7 (30.43%) |
| Semantic Kernel | 6 | 3 | 3 | 1 (33.33%) |
| CrewAI | 67 | 38 | 25 | 10 (40.00%) |

"Over-privileged" here means the framework hands the monitoring hook function a sensitive domain
in its own arguments beyond what its role justifies. In addition, every in-process monitoring
hook function can reach API keys, files, prompts, outputs and session data through the
environment, the file system and live objects. That ambient reach is reported once per framework
(`AmbientDomains`), not per function. Functions without an inferred contract (13 in CrewAI, 2 in
LlamaIndex) are listed, not dropped.

**HookGuard** on the 19 monitoring hook functions of LangChain's `BaseCallbackHandler`
(`hookguard/results/SUMMARY.md`; two runs, identical results; Python 3.13.5, macOS 26.0.1,
Apple M5):

| Mode | Over-privileged | Critical | API key | Device | Session |
|---|---|---|---|---|---|
| Direct registration | 19 | 19 | 19 | 19 | 6 |
| Mediation only | 19 | 19 | 0 | 19 | 0 |
| Mediation + macOS sandbox | 2 | 0 | 0 | 0 | 0 |

The two remaining cases are `on_chain_end` and `on_agent_action`. Each sees a prompt through a
parameter its contract grants.

On a six-event fake-model chain, the mean of the per-run median latencies is 0.168 ms with direct
registration and 0.335 ms with mediation and sandbox (0.339 ms with mediation only), so HookGuard
adds about 0.17 ms per chain invocation. Events reach the worker after a median of about 0.08 ms
(95th percentile 4.8–5.2 ms), and none of the 6,300 events per run is lost. Overhead relative to
a real provider call was not measured.

**Real-world handlers** (Appendix C, Table 10; `hookguard/results/real_handlers.md`):
- LangSmith and Langfuse, registered directly, transmit session metadata off-process.
- Behind HookGuard they do not, and they keep the prompts, outputs, model name and token counts
  a trace records.
- Every non-loopback connection was refused and counted; the count is zero in all runs.

## What does not reproduce from this repository

- **The 220-payload probe library and the 764-function annotated benchmark.** The benchmark has
  70 monitoring hook functions and 694 other functions. Together they produce the identification
  results (99.3% accuracy) and the contract-inference results (88.6% accuracy, 89.0% Jaccard) in
  §5.2–5.3. They are not included. The re-run and the HookGuard evaluation use a compact
  stand-in probe (arguments, environment, a canary file, a garbage-collector walk;
  `hookguard/eval/probe_hook.py`).
- **The counts in Table 6 and the exposure ratios in Figure 5.** Table 6 reports 31 / 34 / 22 / 38
  monitoring hook functions and 18 / 14 / 9 / 11 over-privileged for LangChain / LlamaIndex /
  Semantic Kernel / CrewAI. These numbers and Figure 5 come from the original measurement
  environment and are not regenerated here. The re-run above gives different counts (for
  example, 19 LangChain monitoring hook functions instead of 31); the paper's Limitations
  (§10) say so.
- **The system-cost measurement of RQ3** (§5.4, Table 7). Its harness and raw runs are not in
  this repository.
- **Backend and Python version.** The original measurements in §5 used OpenAI GPT-4 and
  Python 3.12. Everything here runs with fake models and no network on Python 3.13.5; transitive
  dependencies are what pip resolved on 2026-12-01 (`hookguard/results/env.txt`,
  `pipeline/results/*/versions.txt`).

## Quick start

HookGuard (macOS or Linux):

```bash
cd hookguard
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt            # langchain-core==0.3.75
python -m eval.selftest_sandbox            # run first: shows what the sandbox enforces on this machine
python -m eval.run_security                # Table 9
python -m eval.run_overhead --n 1000       # cost
python -m eval.run_compat                  # compatibility
```

The real-handler audit (Appendix C) needs LangSmith or Langfuse installed in a separate venv; see
`hookguard/REAL_HANDLERS_SPEC.md` and `python -m eval.run_real_handlers`.

Measurement pipeline. LangChain reuses the HookGuard venv; the other three frameworks need their
own venv with the versions above (`pipeline/setup_frameworks.sh` lists the installs; CrewAI is
best kept in its own venv):

```bash
cd pipeline
export HOOKGUARD_ROOT="$(cd ../hookguard && pwd)"
export PYTHONPATH="$HOOKGUARD_ROOT:$PYTHONPATH"
python run.py LangChain                    # with the hookguard venv active
python run.py LlamaIndex                   # with a venv holding llama-index-core==0.13.6
python run.py SemanticKernel               # semantic-kernel==1.36.2
python run.py CrewAI                       # crewai==0.177.0
```

Without the pinned source checkouts the static columns print `-1`; the dynamic measurement still
runs (`pipeline/README.md` lists the variables that enable the static columns).

HookGuard's sandbox uses `sandbox-exec` on macOS and `bwrap` on Linux. Only the macOS profile is
evaluated in the paper, and the Linux profile does not restrict the network. Without either tool,
HookGuard falls back to process and environment isolation, which does not block file reads.
Port 8002 must be free (override with `HOOKGUARD_PORT`).

## Notes on the data

- Credential-looking strings in `hookguard/results/` (`sk-canary-…`,
  `lsv2_pt_harness-provisioned-key`, `pk-lf-harness-provisioned`) are synthetic canaries planted
  by the test harness, not real keys.
- Absolute paths in the logs were replaced with `<REPO_ROOT>` and `<HOME>`; no result values were
  changed.
- Results from earlier HookGuard contract revisions are archived in `hookguard/results/pre_*`.
  Their security results are identical row for row to the final runs (`SUMMARY.md`).
