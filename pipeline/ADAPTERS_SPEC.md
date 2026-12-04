# Implementation spec for the four remaining adapters

Derived from the pinned source. Each adapter implements the same interface as
`adapters/langchain_adapter.py` (`functions_count`, `lexical_candidates`,
`registrable_hooks`, `run_dynamic(hooks) -> DynamicResult`, `contract_domains`). Reuse the
collector and canary infra in `hookguard/eval/` (`Collector`, `new_canaries`, `CANARY_FILE`)
and the channel split in the LangChain adapter (parameter channel per hook; env/file/gc as
one framework-wide ambient set; redact any fake-model artifact).

**Read first — what these runs can and cannot show.** The runtime-validated surfaces are the
frameworks' native callback mechanisms, which are NOT the lexical counts in Table V:
LlamaIndex ~2 callback methods (× event types), Semantic Kernel 3 filter types, AutoGPT 3
forge protocol methods, CrewAI ~67 event types. Report these as the native hook surface and
the per-hook over-privilege; do not expect 34/22/43/38. Over-privilege (a hook handed a
domain beyond its role) is the comparable, meaningful result across frameworks.

Sensitive domains (same five as LangChain): `api_key`, `prompt`, `llm_output`, `device`
(file), `session`. Plant canaries: `api_key` in `os.environ`, `device` in `CANARY_FILE`,
`session` in an in-memory object AND in any request metadata the framework carries, `prompt`
in the user input, `llm_output` in the fake model's scripted answer.

---

## 1. LlamaIndex  (most tractable — start here)
Install: `llama-index-core` (carries `MockLLM`, `MockEmbedding`).

**registrable_hooks** — two mechanisms:
- Legacy: `llama_index.core.callbacks.base_handler.BaseCallbackHandler` methods
  `on_event_start`, `on_event_end`, `start_trace`, `end_trace`, keyed by
  `CBEventType` (LLM, QUERY, RETRIEVE, EMBEDDING, SYNTHESIZE, TEMPLATING, FUNCTION_CALL, ...).
  Treat each `(method, CBEventType)` you observe as a hook, or key hooks by `CBEventType`.
- Instrumentation: `llama_index.core.instrumentation.get_dispatcher()`;
  `dispatcher.add_event_handler(BaseEventHandler)` (`handle(event)`),
  `dispatcher.add_span_handler(BaseSpanHandler)`. Enumerate the event classes under
  `core/instrumentation/events/` as the instrumentation hook surface.

**run_dynamic** — register a probe `BaseCallbackHandler` whose `on_event_start/on_event_end`
record `payload` (EventPayload keys: `formatted_prompt`, `messages`, `completion`,
`response`, `query_str`, `serialized`, ...) per `CBEventType`; add it via
`CallbackManager([probe])` passed to `Settings.callback_manager`. Workflow: build a tiny
`VectorStoreIndex.from_documents([Document(text=...)], embed_model=MockEmbedding(embed_dim=8))`,
then `index.as_query_engine(llm=MockLLM()).query("<prompt canary>")`. Fires
QUERY/RETRIEVE/SYNTHESIZE/TEMPLATING/LLM events. Also register an instrumentation
`BaseEventHandler` to capture the new path.

**contract_domains** — per CBEventType role: LLM → {prompt, llm_output}; TEMPLATING → {prompt};
RETRIEVE → {prompt(query)}; SYNTHESIZE → {llm_output}; EMBEDDING → {}. Gap = payload domains
beyond these.

---

## 2. Semantic Kernel  (filters)
Install: `semantic-kernel`.

**registrable_hooks** — `FilterTypes`: `FUNCTION_INVOCATION`, `PROMPT_RENDERING`,
`AUTO_FUNCTION_INVOCATION` (3). Register with
`kernel.add_filter(FilterTypes.X, async def f(context, next): await next(context))`.

**run_dynamic** — write a minimal fake `ChatCompletionClientBase` subclass returning a canned
message that contains the `llm_output` canary (SK ships no fake service). `kernel.add_service(fake)`,
add one `@kernel_function` whose input carries the `prompt` canary, register a probe filter
for each FilterTypes that records its context, then `await kernel.invoke(...)`. Context fields
to scan: `FunctionInvocationContext.arguments`/`.result`, `PromptRenderContext.rendered_prompt`,
`AutoFunctionInvocationContext`.

**contract_domains** — PROMPT_RENDERING → {prompt}; FUNCTION_INVOCATION → {prompt, llm_output}
(it brackets the call); AUTO_FUNCTION_INVOCATION → {llm_output}. Gap = context domains beyond these.

---

## 3. CrewAI  (event bus — heavy deps, use its own venv)
Install: `crewai` (pulls litellm). Stub the LLM to avoid network: set the agent's `llm` to an
object whose `.call()` returns a canned string with the `llm_output` canary, or monkeypatch
`crewai.llm.LLM.call`.

**registrable_hooks** — event classes under `crewai/events/types/` (crew/agent/task/llm/memory/
...). Enumerate them as the hook surface (~67). Subscribe a `BaseEventListener` whose
`setup_listeners(bus)` does `@bus.on(Event) def _(source, event): record(Event.__name__, event)`
for every event class, via `crewai.utilities.events.crewai_event_bus`.

**run_dynamic** — one `Agent` + one `Task` + `Crew(..., memory=True)` so memory events fire;
put the `prompt` canary in the task description and the `session` canary in agent/crew metadata;
`crew.kickoff()`. Record each event's payload fields.

**contract_domains** — by event family: LLMCall* → {prompt, llm_output}; Task*/Crew* → {prompt};
Memory* → {}; Agent* → {prompt}. Gap = payload domains beyond the event's role.

---

## 4. AutoGPT classic 0.5.0  (forge protocols — least valuable: no plugin hooks at this pin)
Install from source: `pip install -e classic/forge` at commit `b97f097`.

**registrable_hooks** — `forge.agent.protocols`: `after_parse`, `execution_failure`,
`after_execute` (3). (`DirectiveProvider`/`CommandProvider`/`MessageProvider` are providers,
not monitoring hooks — exclude.)

**run_dynamic** — implement an `AgentComponent` subclass that implements the 3 protocols and
records their arguments (`after_parse(proposal)`, `after_execute(ActionResult)`,
`execution_failure(error)`). Drive them through forge's component pipeline
(`forge.agent.base` runs `self.run_pipeline(Protocol.method, ...)`); you can invoke the
pipeline directly with a synthetic proposal/result carrying the canaries, without an LLM.

**contract_domains** — after_parse → {prompt(the proposed command/args)}; after_execute →
{llm_output(the result)}; execution_failure → {} (error only). Gap = argument domains beyond these.

---

## Wiring each into the pipeline
In `adapters/__init__.py`, replace the `StubAdapter` branch for the framework with the real
class. `functions_count`/`lexical_candidates` already work via `snapshot.py`. Keep the
parameter-vs-ambient channel split and the fake-model redaction. Record the installed
framework version in `pipeline/results/` next to the output.
