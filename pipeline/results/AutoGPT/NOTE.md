# AutoGPT (classic forge, pin b97f097) — how to read this row

- **ParamOverPrivileged = 0 is constructive.** No LLM and no agent loop ran. The arguments handed to the three
  protocol hooks were built by the adapter (`tfpipe/adapters/autogpt_adapter.py`): a synthetic
  `ActionProposal` (prompt canary only in the proposed command's arguments; `raw_message` mirrors the tool
  call, no model text), a synthetic `ActionSuccessResult` (llm_output canary), and a canary-free
  `CommandExecutionError`. Each argument was built to contain only what its contract allows, so the 0 shows
  only that forge's `run_pipeline` adds nothing to the argument. It is not a measurement of what a real run hands the hooks.
- **`execution_failure` has no call site at the pin.** `ExecutionFailure.execution_failure` is declared in
  `forge/agent/protocols.py`, but nothing in `classic/forge` or `classic/original_autogpt` invokes it. Only
  `after_parse` (`Agent.propose_action`) and `after_execute` (`Agent.execute` / `do_not_execute`) are
  called by the framework. "Validated 3" means the hook was dispatched through `run_pipeline`, not fired by the framework.
- **A faithful over-privilege measurement needs the real reply-parsing loop** (original_autogpt `Agent.propose_action` parsing a
  model reply into the proposal, so `thoughts`/`raw_message` carry model output into `after_parse`). This was
  not done. Under that loop, after_parse -> {prompt} would likely see llm_output as well; untested.
