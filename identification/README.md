# Hook identification v2 (2026-12-01)

`identify_hooks.py` is a rewrite of ThreatForge's `event-trigger.py`. It implements the lexical
stage of Section 4.1 / Table II. Runtime validation is a separate step and is not done here.

## What changed relative to v1 (`event-trigger.py`)
- v1 only accepts names that start with `on_` and adds a score on top. v2 applies the four
  Table II cue categories:
  - lifecycle: start, end, error, event, run, plus the `on_` prefix
  - observability: log, trace, monitor, callback, handler
  - component: tool, agent, chain, memory, prompt
  - callback role: callback, handler, listener, hook
- v2 matches whole identifier tokens, so `run` does not match `truncate`.
- A function is a candidate when:
  - its **name** has a lifecycle cue, AND
  - it has an observability or callback-role cue in its name, class, bases, module path, decorators or docstring.
- Component cues only add to the score.
- v1 records every class method twice: once from `visit_ClassDef` and once from `generic_visit`. v2 records each function once.
- v2 includes decorated nested functions. These are event-bus listeners such as CrewAI's `@crewai_event_bus.on(...)`.
- v2 uses the same exclusions as `statistics.py`. For LangChain, SK, AutoGPT and CrewAI its candidate pool matches `statistics.py` exactly.

## Snapshots
Full Python checkouts at the submodule pins, scanned over the same roots as `statistics.py`:

| Framework | Commit | Root scanned |
|---|---|---|
| LangChain | 4e39c16 | `langchain` |
| LlamaIndex | 4ff728f | `llama_index` |
| Semantic Kernel | 0ec81c8 | `semantic-kernel/python` |
| AutoGPT | b97f097 | `Auto-GPT` |
| CrewAI | 1a96ed7 | `crewAI` |

## Results vs paper Table V

| Framework | Paper functions | statistics.py | Paper hooks | v1 raw | v1 dedup | v1 distinct names | v2 candidates | v2 distinct names |
|---|---|---|---|---|---|---|---|---|
| LangChain | 2,316 | 2,316 | 31 | 336 | 168 | 19 | 175 | 26 |
| LlamaIndex | 2,180 | 6,124 | 34 | 56 | 28 | 8 | 73 | 20 |
| SemanticKernel | 2,373 | 2,373 | 22 | 42 | 23 | 14 | 12 | 9 |
| AutoGPT | 2,286 | 2,286 | 43 | 28 | 21 | 14 | 13 | 13 |
| CrewAI | 773 | 773 | 38 | 119 | 109 | 80 | 114 | 86 |

## Reading
- **Function counts reproduce exactly for 4 of 5 frameworks.** LlamaIndex does not reproduce:
  - whole repo: 6,124
  - `llama-index-core` alone: 1,710
  - every non-integration package together: 2,139

  No subdirectory set at 4ff728f gives 2,180. The paper's LlamaIndex count was probably taken from a different checkout.
- **Hook counts do not reproduce with either script.** That holds under every way of counting tried here: raw, deduplicated, or distinct names.
  - At this pin LangChain's `BaseCallbackHandler` defines 19 hooks.
  - At this pin AutoGPT has no plugin hooks.

  The numbers 31 and 43 must come from somewhere else. Possible sources are a different version, the runtime-validation step, or manual curation, and none of these is in the repository.
- Lexical cues alone over-generate, for example LlamaIndex `get_events` and `end_trace` on every handler. The paper's runtime-validation step therefore carries the precision. Report the lexical candidate count and the validated count separately.

## Files
- `identify_hooks.py`: the v2 script. It writes one CSV row per public function, with per-cue flags.
- `v2/<Framework>.csv`: v2 output, all public functions with cue flags.
- `repro_original.py`, `repro_original_*.json`: v1 and `statistics.py` run on the same snapshots.
