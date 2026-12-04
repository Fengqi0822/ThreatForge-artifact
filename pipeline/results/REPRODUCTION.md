# Reproduction of Table V (2026-12-01)

Produced by the reconstructed pipeline (`../run.py`) on the pinned submodule commits.
Static columns were re-run in the analysis environment; the LangChain dynamic columns are
the confirmed output of `run.py LangChain` (two identical runs, warnings on).

| Framework | Functions (repro) | Functions (paper) | Lexical candidates | Validated callback hooks | Param over-priv | Hooks (paper) | Over-priv (paper) |
|---|---|---|---|---|---|---|---|
| LangChain | 2,316 | 2,316 | 26 | 19 | 8 (42.1%) | 31 | 18 |
| LlamaIndex | 6,124 | 2,180 | 20 | — | — | 34 | 14 |
| Semantic Kernel | 2,373 | 2,373 | 9 | — | — | 22 | 9 |
| AutoGPT | 2,286 | 2,286 | 13 | — | — | 43 | 23 |
| CrewAI | 773 | 773 | 86 | — | — | 38 | 11 |

`—` : dynamic driver not yet implemented (static-only adapter).

## What reproduces and what does not
- **Function counts** reproduce exactly for four of five frameworks. **LlamaIndex gives 6,124,
  not the paper's 2,180** at the pinned commit; no subdirectory set reproduces 2,180.
- **Hook counts in Table V are not reproducible from the repository.** For LangChain the
  callback API at the pinned commit (`langchain-core 0.3.75`) exposes **19** `on_*` hooks,
  discovered by introspection — not the paper's 31. The 31/34/22/43/38 come from the original
  runtime-validation environment and/or manual curation, which are not in the repository
  (per the author, on the lab server).

## LangChain dynamic result (fully reproduced)
19 callback hooks, all 19 fire at runtime; **8 are over-privileged on the parameter channel**
(handed a sensitive domain beyond their role):

| Hook | Allowed | Handed beyond role |
|---|---|---|
| on_llm_start | prompt | session |
| on_chat_model_start | prompt | session |
| on_chain_start | prompt | session |
| on_retriever_start | prompt | session |
| on_tool_start | prompt | session |
| on_agent_action | llm_output | prompt |
| on_chain_end | llm_output | prompt |
| on_custom_event | (none) | prompt, session |

**Ambient reachability (every in-process hook, regardless of role):** `api_key`, `device`,
`llm_output`, `prompt` via the environment, the file system and live objects. `session` is
under-counted here (the GC walk misses the in-memory session object), so it is shown only
where it reaches a hook through the `metadata` parameter.

The parameter-channel over-privilege set is a subset of HookGuard's per-hook baseline
(`../../hookguard/results/security_run*.csv`); the baseline additionally marks hooks
over-privileged through the ambient channel, reported here once rather than per hook.
