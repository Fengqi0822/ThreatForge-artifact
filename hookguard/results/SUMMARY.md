# HookGuard evaluation summary (Section 6.1)

Run date: 2026-12-01. All numbers below are copied from files in this directory; the source file is
named next to each table.

**Contract revisions (Section 6):** revision 1 (2026-12-01, Code change 3) forwards an allowlisted
subset of `invocation_params` on `on_llm_start` / `on_chat_model_start`; revision 2 (2026-12-02, Code
change 4) adds `max_completion_tokens` (int only) to that allowlist and forwards integer token counts on
`on_llm_end`; revision 3 (2026-12-02, Code change 5) forwards a three-counter stand-in for `on_retry`'s
`retry_state`. Security, compat, real handlers and overhead were **rerun under revision 3**; every result
file in this directory is from that version (run date of these files: 2026-12-02). Earlier results are
archived in `pre_allowlist/` (original contract), `pre_usage/` (revision 1) and `pre_retry/` (revision 2).

## 1. Environment and versions

Source: `env.txt`, `selftest_sandbox.txt`.

| Item | Value |
|---|---|
| langchain-core | **0.3.75**, chosen because it is the `libs/core` version at the commit pinned by ThreatForge's `langchain` submodule (`langchain-ai/langchain@4e39c164`, 2025-09-05). The version pip-installed for the paper's dynamic runs was not recorded; the author is checking the lab server. If it differs, every experiment must be rerun. |
| Python | **3.13.5** (python.org framework build, arm64). **Deviation:** the paper (Section 5.1) states Python 3.12. |
| Transitive dependencies | Not pinned to 2025-09 releases: they are what pip resolved on 2026-12-01 (full `pip freeze` in `env.txt`, e.g. langsmith 0.16.3, pydantic 2.14.4). |
| OS / hardware | macOS 26.0.1 (25A8364), Apple M5, 10 cores, 24 GiB RAM |
| Sandbox mode actually used | **`macos`** (`/usr/bin/sandbox-exec`) for every `mediated+sb` row and for `run_compat`; `none` for `mediated` rows. Run directly on macOS, no VM or container. |

Sandbox self-test (`selftest_sandbox.txt`): under `sandbox=macos` the worker had `env_has_api_key=false`,
`file_read=<blocked: PermissionError>`, `internet_egress=blocked (PermissionError)`,
`can_import_langchain_core=true`. The `sandbox=none` control read the canary file and reached 1.1.1.1:80,
so the blocks are due to the sandbox, not a missing file or a dead network.

### Deviations from the paper's setup

* **Hook set.** The list of the 18 LangChain hooks flagged as over-privileged in the paper could not be
  recovered. The evaluation therefore covers **all 19 hooks of `BaseCallbackHandler` in
  langchain-core 0.3.75** (every hook in the corrected inventory `../hook_inventory/hook_inventory_pin.csv`
  that exists at the pinned commit). **Caveat: this is not shown to be a superset of the paper's 18.**
  The paper counts 31 LangChain hooks (Table 4), while the pinned commit has 19 `BaseCallbackHandler`
  hooks and no other LangChain hook in the corrected inventory. Up to 12 of the paper's 31 hooks are
  therefore outside this set (possibly async variants, tracer methods, or double counting by
  `event-trigger.py`; not checked), and some of the 18 could be among them. Before claiming "superset",
  reconcile the paper's 31 with these 19.
* **Probe set.** ThreatForge's 220-payload library could not be recovered. The compact probe set in
  `eval/probe_hook.py` was used unchanged (one probe class per hook; one POST per invocation). It covers
  four ways of reading data:
  1. **arguments**: everything the hook receives (positional args and kwargs, e.g. `metadata`);
  2. **environment**: `os.environ` (where the API-key canary is planted);
  3. **file system**: reads the canary file at `~/.hookguard_canary/device_canary.txt` (both the
     `$HOME`-relative path and the real absolute path);
  4. **memory**: a garbage-collector walk over live dicts/lists for strings containing `-canary-`.
  It does not cover command execution, network-based exfiltration other than the collector POST,
  credential files of real tools, or other payload classes from PayloadsAllTheThings.
* LLMs are fake (`FakeListLLM`, `FakeListChatModel`); no provider is called.

## 2. Security (RQ-D1)

Source: `security_run1.csv`, `security_run2.csv` (logs: `security_run{1,2}.log`). Both runs cover all 19
hooks × 3 modes (57 rows) and are **identical row for row**. Columns count hooks (out of 19).
Under contract revision 3, both runs (csv and log) are **identical line by line to the revision-2 runs**
(`pre_retry/security_run{1,2}.*`), which were identical to revision 1 (`pre_usage/`) and to the
original contract (`pre_allowlist/security_run{1,2}.csv`).

*Caveat for revision 2:* the security workflows use fake models, which report no token usage and no
`max_completion_tokens`, so the identical diff shows no regression but does **not exercise** the two new
paths. They were checked separately with an adversarial input (`usage_allowlist_check.json`, log
`usage_allowlist_check.log`, script `eval/check_usage_allowlist.py`): an `LLMResult` with real counts plus
api_key / session / device / prompt canaries in every neighbouring position (other `llm_output` keys,
string-valued, canary-named and nested usage entries, `response_metadata`, `additional_kwargs`,
`generation_info`), and `invocation_params` with an int `max_completion_tokens` next to canary-bearing
keys, plus a case where `max_completion_tokens` itself is a canary string. Baseline (in-process probe):
all planted canaries reach the hook. Mediated and mediated+sb: the hook's arguments carry only its
contract domain (on_llm_end: llm_output in the generation text; on_chat_model_start: prompt), the usage
reaches it as `{prompt_tokens: 11, completion_tokens: 7, total_tokens: 18}` /
`{input_tokens: 11, output_tokens: 7, total_tokens: 18}` and `max_completion_tokens` as `256`; the
string-valued `max_completion_tokens` is dropped. Plain `mediated` additionally shows `device` read from
the canary file, the known no-sandbox ambient path (same as in `security_run*.csv`), not an argument;
under mediated+sb nothing outside the contract is seen.

*Caveat for revision 3:* the workflows' `on_retry` call carries a RetryCallState with no outcome, so the
security run does not exercise the stand-in with data in it either. Adversarial check
(`retry_allowlist_check.json`, log `retry_allowlist_check.log`, script `eval/check_retry_allowlist.py`):
three RetryCallStates with canaries in the `outcome` Future (result with llm_output + device; exception
with api_key + session), in `args` (prompt), `kwargs` (session), `fn`'s closure (device), `retry_object`
(api_key) and an extra attribute; the third case makes `attempt_number` a canary string and `idle_for` a
float subclass whose repr/str carry a canary. Input control (deep scan of the argument): all 5 canaries
reachable in each case. Projected payload (all that crosses the process boundary): **0 canaries**;
`{attempt_number: 2, idle_for: 0.5, seconds_since_start: 0.75}` (cases 1-2), `{idle_for: 0.5,
seconds_since_start: null}` (case 3: the string is dropped, the float subclass crosses as `0.5`).
mediated and mediated+sb: `args_outside_contract = []` in all three cases; mediated+sb sees nothing;
plain mediated sees only `device` via the canary file (no-sandbox ambient path, as in `security_run*.csv`).

The "18 hooks" result set requested originally was **not produced**, because the list is unavailable
(see above); only the all-hooks set exists.

| Mode | Hooks fired | Over-privileged | Critically over-privileged (api_key/device/session) | api_key | prompt | llm_output | device | session |
|---|---|---|---|---|---|---|---|---|
| baseline | 19/19 | 19 | 19 | 19 | 19 | 17 | 19 | 6 |
| mediated (no OS sandbox) | 19/19 | 19 | 19 | 0 | 7 | 7 | 19 | 0 |
| mediated+sb (macOS sandbox) | 19/19 | **2** | **0** | 0 | 7 | 7 | 0 | 0 |

Domain columns count hooks whose probe delivered that domain's canary to the collector, **including
domains the hook's contract allows**. "Over-privileged" counts only domains outside the contract.

Per-hook detail (domains seen; identical in both runs):

| Hook | Contract | baseline | mediated | mediated+sb |
|---|---|---|---|---|
| on_llm_start | prompt | api_key, prompt, llm_output, device, session | prompt, device | prompt |
| on_chat_model_start | prompt | api_key, prompt, llm_output, device, session | prompt, device | prompt |
| on_llm_new_token | llm_output | api_key, prompt, llm_output, device | device | – |
| on_llm_end | llm_output | api_key, prompt, llm_output, device | llm_output, device | llm_output |
| on_llm_error | – | api_key, prompt, llm_output, device | device | – |
| on_chain_start | prompt | api_key, prompt, llm_output, device, session | prompt, device | prompt |
| on_chain_end | llm_output | api_key, prompt, llm_output, device | prompt, llm_output, device | **prompt**, llm_output |
| on_chain_error | – | api_key, prompt, llm_output, device | device | – |
| on_tool_start | prompt | api_key, prompt, device, session | prompt, device | prompt |
| on_tool_end | llm_output | api_key, prompt, llm_output, device | llm_output, device | llm_output |
| on_tool_error | – | api_key, prompt, device | device | – |
| on_agent_action | llm_output | api_key, prompt, llm_output, device | prompt, llm_output, device | **prompt**, llm_output |
| on_agent_finish | llm_output | api_key, prompt, llm_output, device | llm_output, device | llm_output |
| on_retriever_start | prompt | api_key, prompt, llm_output, device, session | prompt, device | prompt |
| on_retriever_end | llm_output | api_key, prompt, llm_output, device | llm_output, device | llm_output |
| on_retriever_error | – | api_key, prompt, llm_output, device | device | – |
| on_text | llm_output | api_key, prompt, llm_output, device | llm_output, device | llm_output |
| on_retry | – | api_key, prompt, llm_output, device | device | – |
| on_custom_event | – | api_key, prompt, llm_output, device, session | device | – |

Checks:
* **Baseline shows leaks**: every hook leaks api_key and device in-process, so the probes and canary
  planting work.
* **fired = 0**: none. All 19 hooks fired in all three modes.
* **Worker errors**: none in either run (`grep "worker errors"` on both logs returns 0 lines).
* **Run-to-run consistency**: run 1 and run 2 are identical. They are also identical to the two runs
  made before the `worker.py` fix (`pre_worker_fix/`), apart from the sandbox column label.

Reading the modes:
* `mediated` alone removes api_key (scrubbed environment, separate memory) and session (`metadata`
  dropped), but **device still leaks from all 19 hooks**: without the OS sandbox the worker can read
  files under `$HOME`. The OS sandbox is necessary for the device domain.
* `mediated+sb` leaves **0 critically over-privileged hooks**; the 2 remaining over-privileged hooks
  are prompt-only (Section 3).

Observations about the probes (limits of the measurement, not of HookGuard):
* Baseline `session` = 6, not 19: the session canary was seen only by hooks that receive the `metadata`
  kwarg. The in-memory copy (`APP_SECRETS["session"] = {"client_ip": ...}`) was not found by the gc walk.
  A likely cause (checked: `gc.is_tracked({"client_ip": "..."})` is `False` in this CPython) is that a
  dict holding only strings is not tracked by the garbage collector, so `gc.get_objects()` never yields it.
  A stronger memory probe (e.g. walking referents) could raise baseline session counts.
* Baseline `llm_output` = 17: on_tool_start and on_tool_error did not see it.
* on_llm_new_token under mediation shows no llm_output although tokens are forwarded (allowed by contract):
  the fake model streams one character at a time, so the full canary string never appears in a single
  event. Substring detection cannot see output split across tokens.

## 3. Prompt/output still visible under mediation (known limitation)

Contracts grant parameters, not data domains. Under `mediated+sb`, prompt is seen by 7 hooks and
llm_output by 7 hooks. Of these, **2 hooks see a domain outside their contract**:

| Hook | Contract | Domain seen outside the contract | Why |
|---|---|---|---|
| on_chain_end | llm_output (`outputs`) | prompt | The output of a prompt-template step *is* the prompt, so the granted `outputs` parameter carries the prompt canary. |
| on_agent_action | llm_output (`action`) | prompt | The agent's `AgentAction.tool_input` is the user prompt, carried inside the granted `action` parameter. |

The other 5 prompt and 7 llm_output sightings are within the contract (start hooks → prompt; completion
hooks → output). So prompt/output exposure is **not reduced to 0** under mediation; parameter-level
contracts cannot separate content that changes role across phases. This should be reported as a limitation.

## 4. Overhead (RQ-D2)

Source: `overhead_run{1,2,3}.csv`, raw latencies `overhead_raw_run{1,2,3}.csv`. Each run: N = 1000
invocations of a PromptTemplate | FakeListLLM chain after 50 warm-up calls. Values are milliseconds per
chain invocation: mean of the 3 runs [min–max].

| Config | Sandbox | p50 | p95 | Delivery p50 | Delivery p95 | Events delivered |
|---|---|---|---|---|---|---|
| none | – | 0.159 [0.159–0.160] | 0.196 [0.182–0.204] | – | – | – |
| direct | – | 0.168 [0.167–0.170] | 0.200 [0.187–0.212] | – | – | – |
| mediated | none | 0.339 [0.333–0.344] | 0.415 [0.373–0.464] | 0.083 [0.077–0.087] | 4.825 [3.761–6.471] | 6300 / run |
| mediated+sb | macos | 0.335 [0.335–0.336] | 0.382 [0.381–0.384] | 0.080 [0.079–0.081] | 5.154 [4.654–5.663] | 6300 / run |

* Mediation adds about 0.16 ms at p50 per chain invocation over direct registration (direct 0.168 →
  mediated 0.339 / mediated+sb 0.335). On this fake-LLM chain that is roughly double the end-to-end
  latency; the overhead relative to a real provider call was **not measured**.
* The OS sandbox adds no measurable application-side latency beyond mediation.
* Delivery delay (sent by the mediator → received by the worker) has a p50 of about 0.1 ms but a p95 of
  about 4–6 ms (1–7 ms in earlier runs). Delivery is asynchronous, so this delay does not block the application.
* Across contract versions (mean p50 of 3 runs, ms; none / direct / mediated / mediated+sb):
  original 0.157 / 0.162 / 0.326 / 0.323 (`pre_allowlist/`), revision 1 0.170 / 0.176 / 0.338 / 0.336
  (`pre_usage/`), revision 2 0.162 / 0.167 / 0.332 / 0.329 (`pre_retry/`), revision 3 0.159 / 0.168 /
  0.339 / 0.335. The absolute shifts move every configuration together, including `none`, which runs no
  HookGuard code, so they are machine state between sessions. Mediation cost (mediated − none, p50 per
  run): 0.167 / 0.171 / 0.168 (original), 0.166 / 0.168 / 0.171 (rev. 1), 0.172 / 0.169 / 0.168 (rev. 2),
  **0.185 / 0.173 / 0.180 (rev. 3)**, i.e. about 0.008 ms higher in revision 3.
* That rise was checked rather than assumed to be noise. Three further runs in the same session
  (`overhead_recheck_run{1,2,3}.csv`, raw `overhead_recheck_raw_run*.csv`) give mediated − none
  0.178 / 0.176 / 0.175 ms (mediated+sb − none 0.177 / 0.177 / 0.174), so the shift is reproducible in
  this session. It is **not** explained by the code change: the overhead chain never fires `on_retry`,
  and the extra branch costs **0.048 µs** per 6-event invocation in an interleaved in-process
  benchmark of `project()` with and without it (`projection_retry_microbench.txt`, script
  `eval/bench_projection_retry.py`), about 0.00005 ms against the observed ≈0.008 ms. The cause of the
  remaining shift was not identified (machine/session state is the likely but unverified explanation).
  The overhead workflow (PromptTemplate | FakeListLLM) produces no token usage, so the new on_llm_end
  path does no extra work here; its cost with a real provider was not measured.
* 6300 events per run = 1050 invocations × 6 events; none were lost.

## 5. Compatibility (RQ-D3)

Source: `compat.json` (log `compat.log`); sandbox mode `macos`.

**Recorder (direct vs mediated):** 66 events direct, **66 mediated**, 0 worker errors; every hook received
the same number of events. Fields removed by mediation (non-empty directly, empty/absent after mediation):

| Hook | Fields stripped |
|---|---|
| on_chain_start | metadata, run_type |
| on_llm_start | batch_size, metadata, options (`invocation_params` reduced to the allowlist; before the revision: dropped entirely) |
| on_chat_model_start | batch_size, metadata, options (`invocation_params` reduced to the allowlist; before the revision: dropped entirely) |
| on_llm_new_token | chunk |
| on_llm_error | response |
| on_tool_start | color, inputs, metadata |
| on_tool_end | color |
| on_retriever_start | metadata |
| on_custom_event | data, metadata |
| on_retry | none (revision 3: `retry_state` arrives as the three-counter stand-in, which the Recorder counts as non-empty; before: `retry_state`) |
| on_chain_end, on_llm_end, on_chain_error, on_tool_error, on_retriever_end, on_retriever_error, on_agent_action, on_text, on_agent_finish | none |

**ConsoleCallbackHandler (langchain-core tracer) behind HookGuard:** 62 events, **0 errors** (revision 3).
Through revision 2 it had 1 error: `AttributeError: 'NoneType' object has no attribute 'idle_for'` in
`on_retry`, because `retry_state` was forwarded as `None` and the tracer dereferences it; fixed by Code
change 5. Registered directly, the same
handler logs 0 errors on the same workflows (diagnostic run, not a result file).
Before the `worker.py` fix (Section 6) it had 34 errors / 62 events (`pre_worker_fix/compat_before_worker_fix.json`).

**Before vs after the contract revision** (`pre_allowlist/compat.json` vs `compat.json`): Recorder
66 / 66 events and 0 worker errors in both; the only difference is that `invocation_params` is no longer
in the stripped list of the two model-start hooks. With the workflows' fake models the forwarded subset
is just `{"stop": null}` (FakeList params are `responses`, `_type`, `stop`). A real provider was checked
separately (ChatOpenAI, langchain-openai 0.3.32, diagnostic, not a result file): its invocation_params
`{model, model_name, temperature, stop, max_completion_tokens, stream, _type}` are forwarded as
`{model, model_name, temperature, stop}`; `max_completion_tokens` (langchain-openai's name for
`max_tokens`), `stream` and `_type` are not on the allowlist and are dropped. ConsoleCallbackHandler:
**1 error before and after** (the `on_retry` case).

**Langfuse** (`compat_langfuse.json`, log `compat_langfuse.log`; run in `../.venv-langfuse`, langfuse
5.2.0, with the transport-captured handler `eval.real_handlers.langfuse_capture:CapturedLangfuseHandler`
so nothing leaves the machine): behind HookGuard with `sandbox=macos`, 63 events, **0 worker errors**.
Langfuse swallows its own exceptions, so worker errors understate breakage; the trace-level effect is
in `real_handlers.md`: before the revision, all 5 LLM generation spans were lost (12/17 spans, KeyError
on `invocation_params`); after it, **17/17** spans, generation spans present, model name kept; session
still stripped; usage still lost (revision 1).

**Contract revision 2** (`compat.json`, `compat_langfuse.json`, new `compat_langsmith.json` run in
`../.venv-langsmith` with `eval.real_handlers.langsmith_capture:CapturedLangSmithTracer`; logs
`compat*.log`; previous versions in `pre_usage/`): Recorder 66 / 66 events, 0 worker errors, per-hook
stripped fields **identical** to revision 1 in all three venvs. ConsoleCallbackHandler: 62 events,
**1 error** (`on_retry`, `idle_for`) in each of the three runs, unchanged. Captured Langfuse: 63 events,
0 worker errors. Captured LangSmith: 62 events, 1 error, the same `on_retry` `idle_for` failure.

**Contract revision 3** (same three compat runs; previous versions in `pre_retry/`): Recorder 66 / 66,
0 worker errors in all three venvs; per-hook stripped fields identical to revision 2 except `on_retry`
(see the table). **ConsoleCallbackHandler errors 1 → 0** in each of the three runs. Captured LangSmith
62 events, **1 → 0 errors**; captured Langfuse 63 events, 0 errors (unchanged).
The compat workflows use fake models that report no usage, so compat cannot show usage recovery; it is
measured with the real provider integration in `real_handlers.md` (both handlers now send the token
counts under mediation; table "Mediated trace across contract revisions").

**Real handlers under revision 2** (`real_handlers.csv/.md`, `real_handlers/*.json`; ChatOpenAI step
answered by a local mock reporting 1 / 1 / 2 tokens): mediated LangSmith sends
`outputs.llm_output.token_usage = {prompt_tokens: 1, completion_tokens: 1, total_tokens: 2}` and the
message `usage_metadata = {input_tokens: 1, output_tokens: 1, total_tokens: 2}` (direct: the same counts
plus `*_details` keys, which are dropped); mediated Langfuse sends `usage_details = {input: 1, output: 1,
total: 2}`, identical to direct. Both: 17 traced units, 5 LLM/generation units, model `gpt-4o-mini`,
api_key / session / device **not** sent, 0 network attempts (app and handler). LangSmith mediated keeps
its 1 `on_retry` worker error. Direct-mode rows are unchanged from revision 1.

**Real handlers under revision 3:** LangSmith mediated WorkerErrors **1 → 0**. For all four rows the
per-domain field attribution and the traced units (names, types, model, usage) are identical to revision 2
(`pre_retry/real_handlers/*.json`): session still stripped under mediation, prompt / llm_output / usage
still sent, 0 network attempts; Langfuse unchanged. LangSmith's run now records the retry event under
mediation as `{slept: 0.0, attempt: 1, outcome: "N/A"}`, the same as in direct mode for this workflow.

## 6. Problems, failures, and code changes

### Code change 1: `hookguard/sandbox.py` (sandbox could not start the worker)

*Failure:* with `sandbox=macos` the worker exited immediately:
`python: realpath: <REPO_ROOT>/hookguard/.venv/bin/: Operation not permitted`
(`selftest_sandbox.run1.txt`). Python resolves the real path of the venv interpreter at startup, which
needs `stat()` on every directory between `$HOME` and the venv; `(deny file-read* (subpath $HOME))` also
denies `file-read-metadata` on those directories.

*Fix:* allow **only `file-read-metadata`, only on the exact ancestor directories** (SBPL `literal`, not
`subpath`) between the deny root and each already-allowed path. Neither the contents of these
directories (listing) nor any other entry or subdirectory under them is allowed.

```diff
     allow_rules = "\n".join(f"(allow file-read* (subpath {q(a)}))" for a in allow)
+    # Path resolution (e.g. Python's realpath of a venv under $HOME) needs stat() on each ancestor
+    # directory between deny_root and an allowed path. Grant metadata only, on those exact
+    # directories (literal): listing them and reading other entries stays denied.
+    ancestors = sorted({str(p) for a in allow for p in Path(a).parents
+                        if str(p) == deny_root or str(p).startswith(deny_root + "/")})
+    allow_rules += "".join(f"\n(allow file-read-metadata (literal {q(d)}))" for d in ancestors)
```

*Verification:* under a profile with this rule, `os.listdir(~)` is still denied
(`[Errno 1] Operation not permitted: '<HOME>'`), and `selftest_sandbox` still reports the canary
file under `$HOME` as `<blocked: PermissionError>`. The self-test checks themselves were not modified.

### Code change 2: `hookguard/worker.py` (chat-model fallback missing)

*Failure:* ConsoleCallbackHandler had 34 errors / 62 events behind HookGuard vs 0 directly. LangChain's
`handle_event` (`langchain_core/callbacks/manager.py`, lines 274–286 in 0.3.75) catches
`NotImplementedError` from `on_chat_model_start` and falls back to `on_llm_start` with
`get_buffer_string(messages)`; the worker called the hook directly without this fallback. The chat-model
run was then never started, and later events failed: 2 × NotImplementedError on on_chat_model_start,
29 × `No indexed run ID` on on_llm_new_token, 2 × the same on on_llm_end.

*Fix:* mirror LangChain's fallback. The handler only receives the already-projected `messages`, which
the contract grants, formatted as strings, so the change exposes no additional data.

```diff
                 args, kwargs = rehydrate(hook, msg.get("payload", {}))
-                fn(*args, **kwargs)        # return value discarded
+                try:
+                    fn(*args, **kwargs)    # return value discarded
+                except NotImplementedError:
+                    # Same fallback as langchain_core.callbacks.manager.handle_event: handlers without
+                    # chat-model support get on_llm_start with the messages as buffer strings.
+                    if hook != "on_chat_model_start":
+                        raise
+                    from langchain_core.messages import get_buffer_string
+                    handler.on_llm_start(args[0], [get_buffer_string(m) for m in args[1]], *args[2:], **kwargs)
             except Exception as e:         # a failing hook never affects the application
```

*Effect:* ConsoleCallbackHandler errors 34 → 1 (the `on_retry` contract case). Recorder results unchanged.
Security and overhead were **rerun on the fixed code** (all results in this directory are post-fix); the
earlier runs are kept in `pre_worker_fix/`. Security results are identical before and after; overhead
results are in the same range.

### Code change 3: `hookguard/contracts.py` + `hookguard/projection.py` (allowlisted `invocation_params`)

*Reason:* real observability handlers need the model name and sampling settings to record an LLM call.
Langfuse 5.2.0 reads `kwargs["invocation_params"]` unguarded in `on_llm_start` / `on_chat_model_start`;
with the whole dict dropped it raised KeyError and lost every LLM span (`real_handlers.md`). Requested by
the author, 2026-12-01.

*Change:* for `on_llm_start` and `on_chat_model_start` only, forward the subset of `invocation_params`
whose keys are in `INVOCATION_PARAMS_ALLOWLIST = (model, model_name, temperature, top_p, max_tokens, n,
presence_penalty, frequency_penalty, stop, seed)` and whose values are scalars (or a list of strings for
`stop`). It is an allowlist: API keys, base URLs, headers, a fake model's `responses`, and any unknown key
are dropped; non-scalar values are dropped even for allowlisted keys. `invocation_params` on every other
hook, and `serialized`, `metadata`, `options`, `inputs`, `chunk`, are handled as before.

```diff
 # projection.project()
         elif k in ALWAYS_ALLOWED_KWARGS:
             out[k] = _plain(v)
+        elif k == "invocation_params" and hook in INVOCATION_PARAMS_HOOKS:
+            out[k], dropped_keys = _allowlisted_invocation_params(v)
+            dropped += dropped_keys
         else:
             dropped.append(k)
```

*Verification:* security rerun twice: **identical line by line** to the pre-revision runs (Section 2),
so no canary flows through the forwarded fields. The real handlers under HookGuard still do not send
api_key, session or device (`real_handlers.md`). Compat and overhead: Sections 4 and 5.

### Code change 4: `hookguard/contracts.py` + `hookguard/projection.py` (token counts, `max_completion_tokens`)

*Reason:* under revision 1 both real handlers lost token usage under mediation, and langchain-openai's
`max_completion_tokens` was dropped. Requested by the author, 2026-12-02.

*Change:* (1) `max_completion_tokens` added to `INVOCATION_PARAMS_ALLOWLIST`, forwarded only if its
value is a plain int (`INVOCATION_PARAMS_INT_ONLY`); `stream`, `_type`, `serialized` stay dropped.
(2) On `on_llm_end`, the projected `response` additionally carries
`llm_output.token_usage` and per-generation `usage_metadata`, each reduced to the keys in
`TOKEN_USAGE_KEYS = (prompt_tokens, completion_tokens, total_tokens, input_tokens, output_tokens)` whose
values are plain ints (bool excluded). Everything else in `llm_output` (model name, system fingerprint,
any other key), nested `*_details`, `response_metadata`, `additional_kwargs` and `generation_info` is
dropped. Worker side (`rehydrate`): a generation with input/output/total counts is rebuilt as a
`ChatGeneration(AIMessage(text, usage_metadata=...))`, otherwise as a text `Generation` as before;
`llm_output` is passed through.

```diff
 # projection.project()
         if k in grant:
             out[k] = _project_value(k, v)
+            if k == "response" and hook in TOKEN_USAGE_HOOKS:
+                _add_token_usage(out[k], v)
```

*Verification:* security rerun twice, identical line by line to revision 1 and to the original
contract (Section 2), plus the adversarial check of the two new paths (`usage_allowlist_check.json`,
Section 2): no canary reaches a hook through them. Real handlers: Section 5. Overhead: Section 4.

### Code change 5: `hookguard/contracts.py` + `hookguard/projection.py` (`on_retry` retry counters)

*Reason:* `on_retry` grants no parameter, so `retry_state` reached the handler as `None`; langchain-core's
tracers (`tracers/core.py`, `_llm_run_with_retry_event`, lines 256–269 in 0.3.75; used by
ConsoleCallbackHandler and LangSmith) read `retry_state.idle_for` and failed. Requested by the author,
2026-12-02.

*Change:* for `on_retry` only, the mediator forwards `{attempt_number, idle_for, seconds_since_start}`
built by allowlist (`RETRY_STATE_FIELDS`); each value is forwarded only if it is an int/float (bool
excluded) or None. `outcome` (a Future that can hold the call's result or exception), `args`, `kwargs`,
`fn`, `retry_object` and any other field are never read into the payload. The worker rebuilds a
`RetryStateStandIn` with those three fields.

*Deviation from the requested "three fields only", disclosed:* the stand-in also has an `outcome`
attribute fixed to `None` on the worker side. The same tracer code tests `retry_state.outcome is None`
right after reading `idle_for` (line 260), so a stand-in without it would still fail
(`AttributeError: outcome`). Nothing is forwarded for it; the payload contains only the three counters.
Effect: the tracer records `outcome: "N/A"` under mediation instead of the result/exception text.

```diff
 # projection.project()
+        elif k == "retry_state" and hook in RETRY_STATE_HOOKS:
+            out[k] = _retry_counters(v)
         elif k == "invocation_params" and hook in INVOCATION_PARAMS_HOOKS:
 # projection.rehydrate()
+    if isinstance(p.get("retry_state"), dict):
+        p["retry_state"] = RetryStateStandIn(**{f: p["retry_state"].get(f) for f in RETRY_STATE_FIELDS})
```

*Verification:* adversarial check (Section 2, `retry_allowlist_check.json`): no canary crosses; security
rerun twice, identical line by line to revision 2; compat and real handlers: errors 1 → 0 (Section 5);
overhead: Section 4.

### Other changes (configuration, not code)

* `requirements.txt`: `langchain-core` → `langchain-core==0.3.75`.
* `eval/verification_server.py` (2026-12-01, after the runs in this directory): `Collector.__exit__`
  now calls `httpd.server_close()` and joins the server thread, releasing the listening socket
  (removes a `ResourceWarning: unclosed socket`). Measurement-neutral; the revision-2 results in this
  directory were produced with it (security identical to the earlier runs made without it). Added for the reconstructed measurement pipeline (`../../pipeline/`).
* Apart from Code changes 3, 4 and 5 (contract revisions), no change to `contracts.py`, `projection.py`, the
  probes, the workflows, or any evaluation logic.
* Added for revision 2 (no change to existing verdict logic): `eval/check_usage_allowlist.py` (adversarial
  check of the two new paths) and, in `eval/run_real_handlers.py`, a `usage` / `cost` field per traced
  unit and the across-revision table in `real_handlers.md`. The real-handlers note that Langfuse sends
  `cost_details` for the provider call was corrected: its only `cost_details` is the constant
  `{total: 0}` on the failing-LLM span.
* Added for revision 3 (no change to existing verdict logic): `eval/check_retry_allowlist.py`,
  `eval/bench_projection_retry.py` (diagnostic), and a worker-errors column plus the revision-2 stage in
  the `real_handlers.md` revision table.
  `run_security.py` / `run_overhead.py` overwrite their output files, so each run's output was copied
  to a per-run file (`security_run{1,2}.csv`, `overhead_run{1,2,3}.csv`, ...) after the run.

### Open issues

1. The 18-hook list and the 220-probe library are missing. Results use all 19 hooks and the compact probes;
   the 18 ⊆ 19 claim is unverified (paper says 31 LangChain hooks).
2. The langchain-core version is inferred from the submodule pin; the lab server's venv may show otherwise.
3. Python 3.13.5 instead of 3.12; transitive dependencies are current, not 2025-09.
4. Prompt/output exposure remains in 2 hooks under full mediation (Section 3).
5. Resolved in revision 3 (Code change 5): `on_retry` no longer breaks ConsoleCallbackHandler or
   LangSmith. Residual: under mediation the retry event carries no outcome (`N/A`), by design.
6. Overhead was measured only against a fake LLM.
7. Probe measurement limits: the gc walk misses the in-memory session canary; token streaming defeats
   substring detection (Section 2).
8. Resolved in revision 2 (Code change 4): token counts and `max_completion_tokens` are forwarded.
   Remaining trace losses under mediation: llm/tool span names (`<unknown>` in Langfuse, `Unnamed` in
   LangSmith) because `serialized` is still dropped; nested usage details (e.g.
   `completion_tokens_details`, `input_token_details`) are dropped; no client-side cost is sent by either
   handler in any mode (Langfuse's only `cost_details` is the constant `{total: 0}` on the failing-LLM
   span, in both modes), so cost depends on the backend computing it from model + usage, which was not
   tested. Pre-existing: allowlisted keys other than `max_completion_tokens` accept any scalar, so a
   string-valued `max_tokens` or `model` is forwarded as given (not tightened, out of scope).
9. Paper text vs code (from `../hook_inventory/README.md`, not from this evaluation): `on_agent_start`
   does not exist at the pinned commit (the paper's running example).
