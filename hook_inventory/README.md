# Hook inventory re-collection (corrected 2026-12-01)

Static re-collection of monitoring hooks in the five LIFs: latest main branches (2026-11-26..30)
vs. the submodule commits pinned in the ThreatForge repo (the paper's actual sources):

| Framework | Pinned commit | Date |
|---|---|---|
| LangChain | 4e39c164bb55 (langchain-core 0.3.75) | 2025-09-05 |
| LlamaIndex | 4ff728f0e481 | 2025-09-06 |
| Semantic Kernel | 0ec81c8a14ce | 2025-09-05 |
| AutoGPT | b97f097c9dbf (classic agpt 0.5.0) | 2025-09-05 |
| CrewAI | 1a96ed7b0019 | 2025-09-05 |

`hook_inventory_pin.csv` is the corrected comparison (column `in_2025_10_snapshot` now means
"present at the pinned commit"). `hook_inventory_v2.csv` used 2025-10-13 commits and is SUPERSEDED.

Findings at the pinned commits
- LangChain: v1 AgentMiddleware hooks (before_model, ... 6) did not exist yet; on_stream_event is new.
- LlamaIndex: ahandle and 2 instrumentation event types are new.
- CrewAI: 16 control hooks (hooks module, BaseInterceptor) and ~101 event types are new (67 -> 168).
- AutoGPT: NO plugin hooks (on_response etc.) exist at b97f097 under classic/; only forge protocols
  (after_parse, after_execute, execution_failure). The paper's AutoGPT hook set cannot come from this commit.
- LangChain BaseCallbackHandler has NO on_agent_start at 4e39c164 (only on_agent_action / on_agent_finish);
  the paper's running example (Sec. 4.1, Fig. 4) describes on_agent_action under the wrong name.
- event-trigger.py only matches `on_`-prefixed names and counts class methods twice.
