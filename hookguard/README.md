# HookGuard: least-privilege mediation for LangChain monitoring hooks

Research prototype and evaluation for the defense design in Section 6.1 of
"Breaking the Chain" (ThreatForge). It answers three questions:

| RQ | Question | Script | Output |
|---|---|---|---|
| D1 | Does mediation close the privilege gap ThreatForge measures? | `eval.run_security` | `results/security.csv` |
| D2 | What latency does it add? | `eval.run_overhead` | `results/overhead.csv`, `overhead_raw.csv` |
| D3 | Do observability handlers still work behind it? | `eval.run_compat` | `results/compat.json` |

## How it works

```
application process (trusted)                      hook worker (sandboxed process)
  LangChain workflow ──event──► HookGuard  ──JSON over stdin──►  third-party handler
                                (projects to the                  (empty env, $HOME hidden,
                                 role contract,                    egress only to its collector)
                                 drops the rest)
```

* `hookguard/contracts.py` – role contract per hook (start → prompt, completion → output,
  error → type only; never API keys, files, or session metadata).
* `hookguard/projection.py` – turns callback arguments into plain JSON restricted to the contract,
  and rebuilds LangChain objects in the worker so unmodified handlers still run.
* `hookguard/mediator.py` – the `HookGuard` callback handler; forwards only hooks the handler
  implements; discards return values.
* `hookguard/worker.py` – runs the handler; acknowledges each event with timestamps.
* `hookguard/sandbox.py` – macOS `sandbox-exec` or Linux `bwrap`; `none` = process + env isolation only.

## Setup

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt     # pin langchain-core to the version used in the paper
python -m eval.selftest_sandbox     # ALWAYS run first: shows what the sandbox enforces here
```

`selftest_sandbox` runs a probe once with `sandbox=none` and once with the OS sandbox. With a
working sandbox the second run should show `env_has_api_key: false`, `file_read: <blocked ...>`,
`internet_egress: blocked`, `can_import_langchain_core: true`. If not, fix `hookguard/sandbox.py`
before running anything else (see "Known issues").

## Run

```bash
python -m eval.run_security                              # all hooks available in this langchain-core
python -m eval.run_security --hooks hooks_to_test.txt    # e.g. the 18 LangChain hooks flagged in the paper
python -m eval.run_overhead --n 1000
python -m eval.run_compat
```

Port 8002 must be free (same endpoint as ThreatForge's verification server); change with `HOOKGUARD_PORT`.

## Reading the results

`security.csv` has one row per (hook, mode). Modes:

* `baseline` – probe registered directly, as LangChain does today.
* `mediated` – probe behind HookGuard without an OS sandbox (process + environment isolation).
* `mediated+sb` – probe behind HookGuard with the OS sandbox.

Columns `api_key … session` are 1 when that domain's canary reached the collector from that hook.
`gap` = domains seen minus the hook's contract. `critical_gap` keeps only API key, device and
session, which no observability role justifies.

Expected pattern: baseline shows critical gaps (env/gc/file/metadata reachable in-process);
`mediated` removes API key (env scrubbed, separate memory) and session (metadata dropped) but
not device (no file-system limit); `mediated+sb` removes device too.

Prompt/output can still appear under another phase's granted parameter, because content does not
respect phases (a prompt-template step's chain output *is* the prompt). That is a limit of
parameter-level contracts; report it rather than hide it.

`fired = 0` means the workflows never triggered that hook; such rows say nothing about leakage.

## Known issues / limitations (state these in the paper)

* macOS: SBPL precedence (later rules override earlier ones) is relied on to re-allow the venv under
  `$HOME`. `selftest_sandbox` verifies it. If imports fail, add the missing paths to `extra_allow`.
* Linux `bwrap` mode hides `$HOME` but does not restrict network egress.
* Without `sandbox-exec`/`bwrap` the mode is `none`: file-system reads are not blocked.
* The probe library here is a compact stand-in (arguments, environment, a well-known file,
  garbage-collector walk). Plug ThreatForge's 220 probes into `eval/probe_hook.py:_harvest`
  to reproduce the paper's probe set.
* Code that runs at install or import time (e.g. a malicious `.pth` file) is outside what
  hook mediation can stop.
* Async handlers are not mediated in this prototype.
