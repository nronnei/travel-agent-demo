#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
chart=../../helm/travel-agent
image="grafana/alloy:$(helm show values "$chart" | awk '/^  collector:/{c=1} c&&/tag:/{print $2; exit}')"
tmp=$(mktemp -d)
net="alloy-fanout-test-$$"
cleanup() { docker rm -f "$net-recv" "$net-lf" "$net-px" "$net-sut" >/dev/null 2>&1 || true; docker network rm "$net" >/dev/null 2>&1 || true; rm -rf "$tmp"; }
[[ -n "${KEEP:-}" ]] || trap cleanup EXIT

exporters='[{"name":"langfuse","endpoint":"http://'"$net"'-lf:4318","headers":{"x-langfuse-ingestion-version":"4"},"basicAuth":{"username":"pk-lf-test","passwordSecret":"unused"}},{"name":"phoenix","endpoint":"http://'"$net"'-px:4318","headers":{"x-project-name":"travel-agent"}}]'
helm template "$chart" --set otel.enabled=true,otel.upstreamEndpoint="http://$net-recv:4318" \
  --set-json "otel.extraTraceExporters=$exporters" --show-only templates/alloy.yaml |
  awk '/^  config.alloy: \|/{f=1;next} f&&/^---/{exit} f' | sed 's/^    //' >"$tmp/config.alloy"
cp receiver.alloy trace-receiver.alloy "$tmp/"

run() { docker run -d --name "$1" --network "$net" -v "$tmp:/etc/alloy:ro" "${@:3}" "$image" \
  run --stability.level=experimental --storage.path=/tmp/a "/etc/alloy/$2" >/dev/null; }
docker network create "$net" >/dev/null
run "$net-recv" receiver.alloy
run "$net-lf" trace-receiver.alloy
run "$net-px" trace-receiver.alloy
run "$net-sut" config.alloy -p 127.0.0.1::4318 -e TRACE_EXPORTER_LANGFUSE_PASSWORD=sk-lf-test
port=$(docker port "$net-sut" 4318/tcp | head -1 | cut -d: -f2)
for _ in $(seq 1 30); do curl -sf -o /dev/null "http://127.0.0.1:$port/v1/traces" -X POST -H 'content-type: application/json' -d '{}' && break; sleep 1; done

python3 -I fixtures.py | curl -sf -o /dev/null -X POST "http://127.0.0.1:$port/v1/traces" \
  -H 'content-type: application/json' --data-binary @-
sleep 10
for r in lf px; do
  for svc in langgraph parlant inkeep; do
    docker logs "$net-$r" 2>&1 | grep -qF "service.name: Str(travel-agent-$svc)" || { echo "FAIL: $r got no travel-agent-$svc spans"; exit 1; }
  done
done
echo PASS
