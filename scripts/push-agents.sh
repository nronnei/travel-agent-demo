#!/usr/bin/env bash
# Push the Inkeep agents to the local cluster's Inkeep, as project travel-agent-dev,
# pointed at the API in your tilt-<user> namespace. Tilt's travel-agent-inkeep-push
# resource runs this once Inkeep is up, and again when apps/agents/src changes.
#
# The manage API key comes from INKEEP_MANAGE_KEY, or from the Inkeep server's
# Secret in the cluster.
#
# The CLI runs with a throwaway HOME holding only a "local" profile: the user's own
# active profile would otherwise override inkeep.config.ts, and the key is only
# accepted as a Bearer token, which INKEEP_CI mode doesn't send.
#
# Usage: scripts/push-agents.sh dev
# Env:   TILT_NAMESPACE           the namespace (default tilt-$USER)
#        INKEEP_API, INKEEP_UI    the Inkeep API and manage UI (default the Tilt port-forwards)
#        INKEEP_SECRET            namespace/name of the Inkeep server's Secret
#        INKEEP_MANAGE_KEY        the manage API bypass secret, instead of reading it
set -euo pipefail
cd "$(dirname "$0")/.."

if [[ "${1:-}" != dev ]]; then
  echo "Usage: $0 dev" >&2
  exit 1
fi

NAMESPACE="${TILT_NAMESPACE:-tilt-${USER}}"
PROJECT=travel-agent-dev
INKEEP_API="${INKEEP_API:-http://localhost:3850}"
INKEEP_UI="${INKEEP_UI:-http://localhost:3860}"
INKEEP_SECRET="${INKEEP_SECRET:-${NAMESPACE}/travel-agent-inkeep-dev}"

KEY="${INKEEP_MANAGE_KEY:-}"
if [[ -z "${KEY}" ]]; then
  KEY="$(kubectl --context k3d-localdev -n "${INKEEP_SECRET%%/*}" get secret "${INKEEP_SECRET#*/}" \
    -o jsonpath='{.data.INKEEP_AGENTS_MANAGE_API_BYPASS_SECRET}' | base64 -d)"
fi
if [[ -z "${KEY}" ]]; then
  echo "${INKEEP_SECRET} has no INKEEP_AGENTS_MANAGE_API_BYPASS_SECRET." >&2
  exit 1
fi

home="$(mktemp -d)"
trap 'rm -rf "${home}"' EXIT
mkdir -p "${home}/.inkeep"
cat >"${home}/.inkeep/profiles.yaml" <<PROFILE
activeProfile: local
profiles:
  local:
    remote:
      api: ${INKEEP_API}
      manageUi: ${INKEEP_UI}
    credential: none
    environment: production
PROFILE

echo "Pushing Inkeep project ${PROJECT} → API in ${NAMESPACE}" >&2
cd apps/agents
HOME="${home}" \
  INKEEP_PROJECT_ID="${PROJECT}" \
  INTAKE_API_URL="http://travel-agent-api.${NAMESPACE}:3000" \
  INKEEP_AGENTS_API_URL="${INKEEP_API}" \
  INKEEP_AGENTS_MANAGE_API_BYPASS_SECRET="${KEY}" \
  npx inkeep push --project src/projects/travel-agent --profile local
