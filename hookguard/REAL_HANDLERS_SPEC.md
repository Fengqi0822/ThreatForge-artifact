# Experiment: real-world monitoring integrations (audit + HookGuard protection)

Turns "monitoring hooks *can* be over-privileged" into "real, widely-deployed handlers *do*
receive and transmit over-privileged data off-process, and HookGuard stops it." Reuses the
HookGuard harness (`eval/common.py` canaries, `eval/verification_server.py` collector, the
mediator and sandbox). Runs on LangChain with fake LLMs and NO network.

## Honest framing (read first)
A tracing/observability handler legitimately records prompts and outputs -- so "it sees the
prompt" is NOT the finding. The finding is:
1. The framework hands every registered handler the FULL context, so a handler also receives
   the **API key** (from the model config / environment it can read), **session/PII** (via
   `metadata`), and can read the **local file system** -- none of which observability needs.
2. The handler then **transmits** that data **off-process** to a third-party backend by default.
3. HookGuard lets each handler be scoped to its declared need (e.g. a tracer: {prompt,
   llm_output}) and blocks the rest from reaching the handler and from leaving the process.

Report prompt/llm_output separately from api_key/device/session: the first pair is the
handler's legitimate domain for a tracer; the second three are the over-privilege.

## Targets
- **LangSmith** -- `langchain_core`/`langsmith` native tracer (`LangChainTracer`, the default
  when `LANGCHAIN_TRACING_V2=true`). The most widely used.
- **Langfuse** -- `langfuse.langchain.CallbackHandler` (popular open-source).
- (Optional, if time) **Arize Phoenix / OpenInference** -- OTel-based; heavier, do last.
- Skip Helicone (it is a base-URL proxy, not a callback handler -- does not fit the hook model;
  mention in the writeup as a different interception point).

## Method
For each handler:
1. Plant the five canaries (reuse `eval.common.new_canaries` + planting): `api_key` in
   `os.environ` (and in the model's config/kwargs so a handler reading model config sees it),
   `prompt` in the user input, `llm_output` in the fake model's answer, `session` in the
   callback `metadata` and in an in-memory object, `device` in `CANARY_FILE`.
2. **Intercept the handler's outbound transport** so nothing leaves the machine AND the payload
   it WOULD send is captured. Read each package's source to find the send point:
   - LangSmith: patch the `langsmith.Client` request method / the tracer's run-submit path
     (background queue flush). Capture the serialized run (inputs, outputs, extra/metadata).
   - Langfuse: patch the client ingestion/flush (its httpx POST or task-manager flush). Capture
     the batched events.
   Enforce no network as CrewAI did: refuse and COUNT every non-loopback connection/DNS; assert 0.
3. Run a representative LangChain workflow (reuse `eval/workflows.py`) with the handler
   registered **directly**. Scan the captured outbound payload for each canary -> `direct` row.
4. Repeat with the handler registered **behind HookGuard** (mediator + sandbox), with a
   per-handler contract granting only {prompt, llm_output} (the tracer's declared need). Scan
   the captured outbound payload again -> `mediated` row. Also confirm the handler still emits a
   usable trace (its legit prompt/output records are present).

## Output
`hookguard/results/real_handlers.csv` and a short `real_handlers.md`:

| Handler | Mode | api_key | session | device | prompt | llm_output | network attempts |
|---|---|---|---|---|---|---|---|
| LangSmith | direct | ? | ? | ? | yes | yes | 0 (blocked) |
| LangSmith | mediated | -- | -- | -- | yes | yes | 0 |
| Langfuse | direct | ... |

Record each handler's installed version. For every "yes", note the exact field that carried
the canary (as done for CrewAI), so it is auditable and not a probe artifact. State plainly if
a handler does NOT transmit a given domain.

## What this buys the paper
- A real-world-cases result grounded in deployed observability tools (the ICSE rejection reason).
- A defense result on real integrations: HookGuard preserves legitimate tracing while removing
  api_key / session / device exposure and off-process egress of undeclared domains.
