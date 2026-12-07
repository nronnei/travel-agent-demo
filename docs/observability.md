# Observability

`make up` runs the workspace's lgtm stack (Grafana, Tempo, Loki and Prometheus in one pod)
alongside the app, and the app sends it traces and metrics. Grafana is on
http://localhost:3200, with the "Travel agent: cost by backend" dashboard already loaded.
Pod logs reach Loki with no setup.

```
api, langgraph, parlant, inkeep ──OTLP──▶ travel-agent-alloy ──OTLP/HTTP──▶ tilt-lgtm ──▶ Tempo, Prometheus, Grafana
                                          (k8s.pod.ip,
                                           token metric)
```

- The workspace Tiltfile turns OTel on whenever lgtm is in the session
  (`snappt_otlp_endpoint()`), and off with `TILT_LGTM=0 make up`.
- The collector also sends traces to every `otel.extraTraceExporters` entry (OTLP/HTTP,
  optional headers and basic auth). The workspace uses it for Langfuse and Phoenix.
- `otel.anthropicContentMode` (`metadata_only` by default) sets what the Anthropic SDKs
  record. The workspace runs dev with `content`, so LangGraph and Parlant spans carry
  prompts and responses.
- Stop the stack with Ctrl-C like the rest of the session. Don't run `make down`: it
  deletes the whole k3d cluster.
- The dashboard's source is
  `../tilt-workspace/tiltfiles/agent-framework-demo/grafana-dashboards/travel-agent-costs.json`;
  lgtm provisions it on start, so edits made in the Grafana UI are lost on restart.
  `deploy/grafana/README.md` lists its panels.

## Following one Parlant turn

Phoenix (http://localhost:3910, project `travel-agent`) shows a Parlant turn as one
trace, from the API's `POST /api/parlant/:id/messages` down to every model call:

- Parlant's request and engine spans (`compass.*`), nested under the API's call.
  Parlant on its own starts a fresh trace per request; `travel_agent/otel_context.py`
  makes it continue the caller's.
- Each Claude call (`anthropic.messages.create`): system prompt, messages, reasoning,
  reply, tokens and cache reads and writes.
- The knowledge-base lookup (`kb.retrieve`, a retriever span listing the articles),
  with the API's `/api/kb/search` and Bedrock `Retrieve` under it.
- Tool calls (`compass.tool_runner.run`), with the API's `/api/search/web` and its
  Tavily call under it. The tool's name, arguments and result are span events
  (`tool.requested`, `tool.called`, `tool.result`), not attributes, so they're
  in the span's Events tab.
- Which rules matched (`rule.selected`, `rule.ruled_out` events). This doesn't
  decide which tools the model is offered (it gets every tool on the agent's
  rules), and the offered tool list isn't recorded.

Titan embedding calls aren't traced themselves (boto3 has no instrumentation
here), but each batch gets one usage span (`travel_agent.embeddings`), which the
token metric counts.

## Prometheus and OTLP

The dashboard's queries expect the standard OTLP-to-Prometheus translation:

- Series are named like `travel_agent_search_requests_total` and
  `travel_agent_llm_tokens` / `travel_agent_llm_input_tokens`, with attributes as labels
  (`gen_ai_token_type`, `client`, …).
- `job` is `<service.namespace>/<service.name>`, for example
  `travel-agent-dev/travel-agent-api`. The chart sets `service.namespace` from
  `otel.environment` (`dev` gives `travel-agent-dev`), not from the k8s namespace.

lgtm's collector does this translation.

## Kubernetes metadata on spans (optional)

The release's collector stamps each span's resource with the sending pod's IP
(`k8s.pod.ip`), using `k8sattributes` in passthrough mode. If a downstream collector
runs `k8sattributes`, it can then add the right pod, deployment and namespace,
not the release collector's. To make that explicit, match on the resource
attribute first:

```alloy
otelcol.processor.k8sattributes "default" {
  pod_association {
    source { from = "resource_attribute", name = "k8s.pod.ip" }
  }
  pod_association {
    source { from = "connection" }
  }
  // extract { metadata = [...] }, output { ... }
}
```

lgtm doesn't run it, so spans carry no pod or deployment labels locally. Nothing depends on them.

## What the release collector needs

- Alloy runs with `--stability.level=experimental`, but only in this release's
  collector, because the token rule (`otelcol.connector.signaltometrics`) is
  experimental in Alloy 1.21.
- It needs no Kubernetes API access (passthrough mode) and no RBAC.
- `deploy/alloy/test/token-rule.sh` tests the token rule locally with Docker, and
  `deploy/alloy/test/fan-out.sh` tests that traces reach each extra exporter.
