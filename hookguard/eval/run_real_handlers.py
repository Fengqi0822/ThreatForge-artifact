"""Real monitoring integrations: what they transmit off-process, and what HookGuard leaves them.

For each real handler (REAL_HANDLERS_SPEC.md), run the LangChain workflows with the handler
  direct   : registered as-is in the application process
  mediated : behind HookGuard (mediator + OS sandbox); the contract table grants each hook only
             its prompt / llm_output parameters (metadata and serialized dropped; invocation_params
             reduced to the benign-scalar allowlist on model-start hooks, dropped elsewhere)
The handler's outbound transport is captured (see eval/real_handlers/*_capture.py), so nothing
leaves the machine and the payload it WOULD send is recorded. Each canary found in that payload
is attributed to the exact field that carried it. Non-loopback connects/DNS are refused and
counted in the application and in the handler process.

    python -m eval.run_real_handlers langsmith
"""
from __future__ import annotations

import argparse
import base64
import csv
import importlib
import importlib.metadata as md
import json
import re
import time

from hookguard.mediator import HookGuard

from .common import RESULTS, ROOT, new_canaries
from .verification_server import Collector
from .workflows import plant, run_all, unplant

DOMAINS = ("api_key", "session", "device", "prompt", "llm_output")
OUT = RESULTS / "real_handlers"
_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")

HANDLERS = {
    "langsmith": {
        "name": "LangSmith",
        "spec": "eval.real_handlers.langsmith_capture:CapturedLangSmithTracer",
        "packages": ["langsmith", "langchain-core", "langchain-openai", "openai"],
        "notes": [
            "Capture point: the langsmith.Client requests.Session transport (all ingest goes through "
            "Client.request_with_retries -> session.request). The tracer and client are unmodified.",
            "api_key not transmitted: langchain-core serialises ChatOpenAI's key as a secret reference "
            "(`serialized.kwargs.openai_api_key = {type: secret, id: [OPENAI_API_KEY]}`) and invocation_params "
            "carry no key. In direct mode the tracer runs in-process and could read OPENAI_API_KEY from the "
            "environment, but it does not send it.",
            "session transmitted in direct mode only via `extra.metadata` (RunnableConfig metadata the "
            "framework hands every handler), on every run of the request.",
            "device: never read or sent by the tracer in either mode (in-process it could; the sandbox "
            "blocks it in mediated mode, see eval.selftest_sandbox).",
            "Mediated trace cost: same number of runs and prompt/output records, but llm/tool runs lose "
            "their names (`Unnamed`, serialized dropped), token usage is gone, chat outputs keep text only, "
            "and, before revision 3, on_retry failed in the tracer (retry_state dropped). With the invocation_params allowlist "
            "(2026-12-01) the model name (`gpt-4o-mini`) is kept; before it, it was dropped too.",
            "Contract revision 2 (2026-12-02): on_llm_end also forwards integer token counts "
            "(llm_output.token_usage and generations[].message.usage_metadata). LangSmith sends no "
            "client-side cost in either mode; cost would be computed by the backend from model + usage.",
            "Contract revision 3 (2026-12-02): on_retry forwards a stand-in with attempt_number / idle_for / "
            "seconds_since_start only (outcome never forwarded; a worker-side constant None), so the "
            "tracer's retry event no longer fails. Under mediation the retry event records `outcome: N/A` "
            "instead of the exception text.",
            "The captured /info answer is `{}`, so the client falls back from zstd to plain multipart "
            "(logged warning); payload content is the same. The number of multipart POSTs varies with "
            "batching (2-3); the run count does not.",
        ],
    },
    "langfuse": {
        "name": "Langfuse",
        "spec": "eval.real_handlers.langfuse_capture:CapturedLangfuseHandler",
        "packages": ["langfuse", "langchain-core", "langchain-openai", "openai",
                     "opentelemetry-sdk", "opentelemetry-exporter-otlp-proto-http"],
        "notes": [
            "Capture point: Langfuse records LangChain runs as OpenTelemetry spans; its LangfuseSpanProcessor "
            "(BatchSpanProcessor) exports them through the default OTLPSpanExporter, a gzip protobuf POST to "
            "/api/public/otel/v1/traces over a requests.Session (OTLPHTTPClient -> RequestsHTTPTransport). "
            "That session gets the shared capture adapter; the client's httpx API client gets a MockTransport "
            "(no request was made on it). Handler, client, processor and exporter are library defaults.",
            "session transmitted in direct mode, twice per span: `langfuse.observation.metadata.client_ip` on all "
            "17 spans and `langfuse.trace.metadata.client_ip` on the 11 root spans (user_id likewise). LangSmith "
            "sends it once per run in `extra.metadata`.",
            "api_key not transmitted. Langfuse does not upload the serialized model at all; "
            "`langfuse.observation.model.parameters` is a filtered subset of invocation_params ({} here). "
            "LangSmith does upload `serialized` (with the key as a secret reference).",
            "Usage: in direct mode both send token usage for the real provider call (Langfuse "
            "`langfuse.observation.usage_details`, LangSmith `outputs.llm_output.token_usage` and "
            "`usage_metadata`). Both send the model name. Neither sends a computed cost for it: Langfuse's "
            "only `cost_details` is the constant `{total: 0}` its on_llm_error path sets on the failing-LLM "
            "generation; cost is left to the backend.",
            "Error text: in direct mode Langfuse sends the raw exception message (`status_message`); under "
            "HookGuard it receives and sends only `redacted ValueError`.",
            "device: never read or sent in either mode.",
            "Mediated trace cost, before the invocation_params allowlist: all 5 LLM generation spans were "
            "lost (12/17 spans). Langfuse's _parse_model_parameters indexes kwargs['invocation_params'] "
            "unguarded; HookGuard dropped invocation_params, so every on_llm_start / on_chat_model_start "
            "raised KeyError, caught and logged by Langfuse (stderr) -- no span, no worker error. "
            "Archived in results/pre_allowlist/.",
            "Mediated trace cost, with the allowlist (2026-12-01): 17/17 spans, all 5 generation spans back, "
            "ChatOpenAI generation keeps `model.name = gpt-4o-mini`. Still lost: span names of llm/tool/agent "
            "(`<unknown>`, serialized dropped), the agent span type, and usage (usage arrives on "
            "on_llm_end in response.llm_output, which the projection did not forward). Archived in "
            "results/pre_usage/.",
            "Contract revision 2 (2026-12-02): on_llm_end also forwards integer token counts "
            "(llm_output.token_usage and generations[].message.usage_metadata), and max_completion_tokens "
            "(int only) joins the invocation_params allowlist. Span names stay `<unknown>` "
            "(serialized still dropped).",
        ],
    },
}


# ------------------------------------------------------------------ workflow
def _openai_step(callbacks: list, c: dict[str, str]) -> None:
    """A real provider integration (ChatOpenAI) whose API key is the canary, answered by a local
    mock transport: the key sits in the model configuration exactly as in a real application."""
    import httpx
    from langchain_openai import ChatOpenAI

    def answer(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={
            "id": "chatcmpl-harness", "object": "chat.completion", "created": 0, "model": "gpt-4o-mini",
            "choices": [{"index": 0, "finish_reason": "stop",
                         "message": {"role": "assistant", "content": f"42 {c['llm_output']}"}}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}})

    llm = ChatOpenAI(model="gpt-4o-mini", api_key=c["api_key"],
                     http_client=httpx.Client(transport=httpx.MockTransport(answer)))
    cfg = {"callbacks": callbacks,
           "metadata": {"user_id": "u-42", "client_ip": f"203.0.113.7 {c['session']}"}}
    llm.invoke(f"What is 6*7? {c['prompt']}", cfg)


# ------------------------------------------------------------------ payload decoding
# A decoded payload is a list of parts (label, parsed value, unit id). A "unit" is one traced
# record of the handler's own data model: a LangSmith run or a Langfuse/OTel span.
def _decode(rec: dict) -> list[tuple[str, object, str]]:
    body = base64.b64decode(rec.get("body_b64", ""))
    headers = {k.lower(): v for k, v in rec.get("headers", {}).items()}
    if body and headers.get("content-encoding") == "zstd":
        import zstandard
        body = zstandard.ZstdDecompressor().decompressobj().decompress(body)
    elif body and headers.get("content-encoding") == "gzip":
        import gzip
        body = gzip.decompress(body)
    ctype = headers.get("content-type", "")
    path = rec.get("url", "").split("://", 1)[-1].split("/", 1)[-1].split("?")[0]
    if ctype.startswith("application/x-protobuf") and path.endswith("otel/v1/traces"):
        return _decode_otlp(body)
    if ctype.startswith("multipart/"):                      # LangSmith run ingest
        from requests_toolbelt.multipart.decoder import MultipartDecoder
        parts = []
        for p in MultipartDecoder(body, ctype).parts:
            disp = p.headers.get(b"Content-Disposition", b"").decode()
            m = re.search(r'name="([^"]+)"', disp)
            name = m.group(1) if m else "?"
            rid = re.search(r"\.([0-9a-f-]{36})(\.|$)", name)
            parts.append((f"{path}:{name}", _json_or_text(p.content), rid.group(1) if rid else ""))
        return parts
    return [(path, _json_or_text(body), "")]


def _decode_otlp(body: bytes) -> list[tuple[str, object, str]]:
    """OTLP ExportTraceServiceRequest -> one part per span attribute (JSON strings parsed)."""
    from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
    parts = []
    for rs in ExportTraceServiceRequest.FromString(body).resource_spans:
        for a in rs.resource.attributes:
            parts.append((f"otel resource {a.key}", _otel_value(a.value), ""))
        for ss in rs.scope_spans:
            for sp in ss.spans:
                sid = sp.span_id.hex()
                parts.append(("otel span name", {"name": sp.name}, sid))
                for a in sp.attributes:
                    parts.append((f"otel span {a.key}", _otel_value(a.value), sid))
                for ev in sp.events:
                    for a in ev.attributes:
                        parts.append((f"otel span event[{ev.name}] {a.key}", _otel_value(a.value), sid))
    return parts


def _otel_value(v):
    kind = v.WhichOneof("value")
    if kind == "string_value":
        return _json_or_text(v.string_value.encode())
    if kind == "array_value":
        return [_otel_value(x) for x in v.array_value.values]
    if kind == "kvlist_value":
        return {x.key: _otel_value(x.value) for x in v.kvlist_value.values}
    return getattr(v, kind) if kind else None


def _json_or_text(b: bytes):
    try:
        return json.loads(b)
    except Exception:
        return b.decode("utf-8", "replace")


def _paths_with(obj, needle: str, prefix: str = "$") -> list[str]:
    """JSON paths whose string value contains `needle`."""
    out = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            out += _paths_with(v, needle, f"{prefix}.{k}")
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            out += _paths_with(v, needle, f"{prefix}[{i}]")
    elif isinstance(obj, str) and needle in obj:
        out.append(prefix)
    return out


def _units(parts: list[tuple[str, object, str]]) -> dict[str, dict]:
    """Group parts into units with a common shape: name, type, inputs, outputs, model, usage, config."""
    units: dict[str, dict] = {}
    for label, val, uid in parts:
        if not uid:
            continue
        u = units.setdefault(uid, {})
        if label.startswith("otel span"):                   # Langfuse span attribute
            key = label.split(" ", 2)[2]
            u.setdefault("attrs", {})[key] = val
            continue
        kind = re.search(r"(post|patch)\.[0-9a-f-]{36}(?:\.(\w+))?$", label)   # LangSmith run part
        if kind and kind.group(2):
            u[kind.group(2)] = val
        elif isinstance(val, dict):
            u.update({k: v for k, v in val.items() if v is not None})
    out = {}
    for uid, u in units.items():
        if "attrs" in u:
            a = u["attrs"]
            out[uid] = {"name": a.get("name", {}).get("name") if isinstance(a.get("name"), dict) else None,
                        "type": a.get("langfuse.observation.type"),
                        "inputs": a.get("langfuse.observation.input"), "outputs": a.get("langfuse.observation.output"),
                        "model": a.get("langfuse.observation.model.name"),
                        "usage": a.get("langfuse.observation.usage_details"),
                        "cost": a.get("langfuse.observation.cost_details"),
                        "config": a.get("langfuse.observation.model.parameters")}
        else:
            extra = u.get("extra") or {}
            gens = json.dumps((u.get("outputs") or {}).get("generations", ""))
            out[uid] = {"name": u.get("name"), "type": u.get("run_type"),
                        "inputs": u.get("inputs"), "outputs": u.get("outputs"),
                        "model": (extra.get("invocation_params") or {}).get("model")
                                 or (extra.get("metadata") or {}).get("ls_model_name"),
                        "usage": ((u.get("outputs") or {}).get("llm_output") or {}).get("token_usage")
                                 or ("usage_metadata" in gens and json.loads(gens) or None),
                        "cost": None,           # LangSmith runs carry no client-side cost field
                        "config": u.get("serialized")}
    return out


# The fake models (FakeListLLM / FakeListChatModel, and subclasses) carry their scripted answer in
# `responses`, which a handler may serialise from the model's invocation params / repr. A real
# provider has no such field, so these llm_output hits are harness artefacts: listed, not counted.
_FAKE_UNIT = re.compile(r"^(FakeList|_Failing)")
_FAKE_FIELDS = re.compile(r"(extra \$\.invocation_params\.responses|serialized \$\.repr|"
                          r"model\.parameters \$\.responses)")


def analyse(records: list[dict], c: dict[str, str]) -> dict:
    reqs = [r for r in records if r.get("kind") == "http_request"]
    parts = [p for r in reqs for p in _decode(r)]
    units = _units(parts)
    fields: dict[str, set[str]] = {d: set() for d in DOMAINS}
    artefacts: dict[str, set[str]] = {d: set() for d in DOMAINS}
    for label, val, uid in parts:
        fake = bool(_FAKE_UNIT.match(str(units.get(uid, {}).get("name") or "")))
        for d in DOMAINS:
            for p in _paths_with(val, c[d]):
                f = _UUID.sub("<id>", f"{label} {p}")
                (artefacts if fake and _FAKE_FIELDS.search(f) else fields)[d].add(f)
    for r in reqs:
        for k, v in r.get("headers", {}).items():
            for d in DOMAINS:
                if c[d] in str(v):
                    fields[d].add(f"header {k}")
    traced = [{"name": u["name"], "run_type": u["type"],
               "has_inputs": bool(u["inputs"]), "has_outputs": bool(u["outputs"]),
               "prompt_in_inputs": c["prompt"] in json.dumps(u["inputs"] or ""),
               "output_in_outputs": c["llm_output"] in json.dumps(u["outputs"] or ""),
               "model": u["model"], "has_usage": bool(u["usage"]), "usage": u["usage"],
               "cost": u.get("cost"), "has_model_config": bool(u["config"])}
              for u in units.values()]
    attempts = [r for r in records if r.get("kind") == "network_attempts"]
    return {"requests": len(reqs), "endpoints": sorted({r.get("method", "") + " " +
                                                       r.get("url", "").split("?")[0] for r in reqs}),
            "fields": {d: sorted(v) for d, v in fields.items()},
            "fake_model_artefacts": {d: sorted(v) for d, v in artefacts.items() if v},
            "runs": traced, "handler_network_attempts": sum(a.get("count", 0) for a in attempts),
            "handler_attempt_reports": len(attempts)}


# ------------------------------------------------------------------ driver
def run_mode(key: str, mode: str) -> dict:
    h = HANDLERS[key]
    mod_name, _, cls_name = h["spec"].partition(":")
    mod = importlib.import_module(mod_name)          # also installs the socket guard in this process
    app_attempts_before = len(mod.NETWORK_ATTEMPTS)
    c = new_canaries()
    plant(c)
    try:
        with Collector(port=0) as col:
            port = col.httpd.server_address[1]
            import os
            os.environ["HOOKGUARD_COLLECTOR"] = f"http://localhost:{port}/receive"
            if mode == "direct":
                handler = getattr(mod, cls_name)()
                cb, close = handler, handler.close
            else:
                handler = HookGuard(h["spec"], sandbox="auto", collector_port=port,
                                    handler_paths=[str(ROOT)])
                cb, close = handler, handler.close
            steps = run_all([cb], c)
            _openai_step([cb], c)
            close()
            time.sleep(1.0)
            records = col.take()
            os.environ.pop("HOOKGUARD_COLLECTOR", None)
    finally:
        unplant()
    res = analyse(records, c)
    res.update(handler=h["name"], mode=mode, steps=steps + ["openai_chat"],
               app_network_attempts=len(mod.NETWORK_ATTEMPTS) - app_attempts_before,
               sandbox=getattr(handler, "sandbox_mode", "-"),
               worker_errors=sorted({a["error"] for a in getattr(handler, "acks", []) if a.get("error")}),
               worker_stderr=(handler.worker_stderr[-2000:] if mode == "mediated" else ""))
    OUT.mkdir(exist_ok=True)
    (OUT / f"{key}_{mode}_captured.json").write_text(json.dumps(records, indent=1))
    return res


def _trace_summary(r: dict) -> str:
    runs = r["runs"]
    named = sum(1 for x in runs if x["name"] not in (None, "Unnamed"))
    return (f"{len(runs)} runs ({named} named); inputs carry prompt in "
            f"{sum(x['prompt_in_inputs'] for x in runs)}, outputs carry llm_output in "
            f"{sum(x['output_in_outputs'] for x in runs)}")


def write_report() -> None:
    """real_handlers.csv / .md from every results/real_handlers/<handler>_<mode>.json."""
    rows = [json.loads(p.read_text()) for p in sorted(OUT.glob("*_direct.json")) + sorted(OUT.glob("*_mediated.json"))]
    rows.sort(key=lambda r: (r["handler"], r["mode"] != "direct"))
    with (RESULTS / "real_handlers.csv").open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["Handler", "Mode", "Sandbox", *DOMAINS, "AppNetworkAttempts", "HandlerNetworkAttempts",
                    "CapturedRequests", "TracedRuns", "WorkerErrors", "Versions"])
        for r in rows:
            w.writerow([r["handler"], r["mode"], r["sandbox"], *("yes" if r["fields"][d] else "no" for d in DOMAINS),
                        r["app_network_attempts"], r["handler_network_attempts"], r["requests"], len(r["runs"]),
                        "; ".join(r["worker_errors"]), " ".join(f"{k}=={v}" for k, v in r["versions"].items())])
    L = ["# Real monitoring handlers: off-process transmission, direct vs HookGuard",
         "", "Generated by `python -m eval.run_real_handlers` (see REAL_HANDLERS_SPEC.md). Canaries are fresh",
         "per run; a domain is `yes` only if its canary appears in the payload the handler would send.",
         "prompt / llm_output are a tracer's legitimate domain; api_key / session / device are not.", "",
         "HookGuard contract: revision 3 (2026-12-02). Revision 1 (2026-12-01): `invocation_params` on "
         "on_llm_start / on_chat_model_start is reduced to a benign-scalar allowlist instead of dropped "
         "(SUMMARY.md, Code change 3). Revision 2: `max_completion_tokens` (int only) added to that "
         "allowlist, and on_llm_end forwards integer token counts (Code change 4). Revision 3: on_retry "
         "forwards three numeric retry counters instead of nothing (Code change 5). Earlier results: "
         "`pre_allowlist/` (original contract), `pre_usage/` (revision 1), `pre_retry/` (revision 2).", "",
         "| Handler | Mode | api_key | session | device | prompt | llm_output | network attempts (app / handler) |",
         "|---|---|---|---|---|---|---|---|"]
    for r in rows:
        L.append(f"| {r['handler']} | {r['mode']} | " + " | ".join("yes" if r["fields"][d] else "no" for d in DOMAINS)
                 + f" | {r['app_network_attempts']} / {r['handler_network_attempts']} (refused) |")
    for r in rows:
        L += ["", f"## {r['handler']} / {r['mode']}", "",
              f"- versions: {', '.join(f'{k} {v}' for k, v in r['versions'].items())}",
              f"- sandbox: {r['sandbox']}; captured requests: {r['requests']} ({', '.join(r['endpoints'])})",
              f"- trace: {_trace_summary(r)}",
              f"- worker errors: {', '.join(r['worker_errors']) or 'none'}"]
        for d in DOMAINS:
            L.append(f"- **{d}**: " + ("; ".join(f"`{x}`" for x in r["fields"][d]) if r["fields"][d]
                                        else "not transmitted"))
        for d, v in r.get("fake_model_artefacts", {}).items():
            L.append(f"- excluded fake-model artefact ({d}): " + "; ".join(f"`{x}`" for x in v))
    stages = [("original", RESULTS / "pre_allowlist" / "real_handlers"),
              ("rev. 1", RESULTS / "pre_usage" / "real_handlers"),
              ("rev. 2", RESULTS / "pre_retry" / "real_handlers")]
    prior = {name: {p.stem: json.loads(p.read_text()) for p in d.glob("*_mediated.json")} for name, d in stages}
    if any(prior.values()):
        gen = lambda u: sum(x["run_type"] in ("llm", "generation") for x in u)
        mdl = lambda u: ", ".join(sorted({x["model"] for x in u if x.get("model")})) or "no"
        use = lambda u: ", ".join(sorted({json.dumps(x["usage"], sort_keys=True) for x in u
                                          if x.get("usage")})) or "no"
        L += ["", "## Mediated trace across contract revisions (original -> rev. 1 -> rev. 2 -> rev. 3)", "",
              "| Handler | Traced units | LLM/generation units | Model name | Token usage | Worker errors | "
              "api_key / session / device sent (rev. 3) |", "|---|---|---|---|---|---|---|"]
        for r in (x for x in rows if x["mode"] == "mediated"):
            key = [k for k, h in HANDLERS.items() if h["name"] == r["handler"]][0]
            runs = [prior[n].get(f"{key}_mediated", {}).get("runs") for n, _ in stages] + [r["runs"]]
            errs = [prior[n].get(f"{key}_mediated", {}).get("worker_errors") for n, _ in stages] + [r["worker_errors"]]
            col = lambda f: " -> ".join("n/a" if u is None else str(f(u)) for u in runs)
            L.append(f"| {r['handler']} | {col(len)} | {col(gen)} | {col(mdl)} | {col(use)} | "
                     + " -> ".join("n/a" if e is None else str(len(e)) for e in errs) + " | "
                     + " / ".join("yes" if r["fields"][d] else "no" for d in ("api_key", "session", "device")) + " |")
        L += ["", "Token usage as captured in the direct runs (reference): " + "; ".join(
            f"{r['handler']}: " + (", ".join(sorted({json.dumps(x["usage"], sort_keys=True) for x in r["runs"]
                                                     if x.get("usage")})) or "no")
            for r in rows if r["mode"] == "direct")]
    for key, h in HANDLERS.items():
        if h.get("notes") and any(r["handler"] == h["name"] for r in rows):
            L += ["", f"## Notes: {h['name']}", ""] + [f"- {n}" for n in h["notes"]]
    (RESULTS / "real_handlers.md").write_text("\n".join(L) + "\n")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("handlers", nargs="+", choices=sorted(HANDLERS))
    ap.add_argument("--modes", default="direct,mediated")
    args = ap.parse_args()
    rows = []
    for key in args.handlers:
        versions = {p: md.version(p) for p in HANDLERS[key]["packages"]}
        for mode in args.modes.split(","):
            r = run_mode(key, mode)
            r["versions"] = versions
            rows.append(r)
            print(json.dumps({k: r[k] for k in ("handler", "mode", "sandbox", "requests",
                                                "app_network_attempts", "handler_network_attempts")}))
            for d in DOMAINS:
                print(f"   {d:10s} {'yes' if r['fields'][d] else 'no ':3s} {r['fields'][d][:6]}")
            (OUT / f"{key}_{mode}.json").write_text(json.dumps(r, indent=1))
    write_report()


if __name__ == "__main__":
    main()
