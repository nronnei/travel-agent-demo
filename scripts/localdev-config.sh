#!/usr/bin/env bash
set -euo pipefail

APP=agent-framework-demo
SECRET_ID="snappt/localdev/${APP}"
PREFIX="/snappt/localdev/${APP}/"
export AWS_REGION="${AWS_REGION:-us-west-2}"
export AWS_PROFILE="${AWS_PROFILE:-${TILT_FNOX_PROFILE:-workload-dev}}"

SECRET_KEYS=(ANTHROPIC_API_KEY TAVILY_API_KEY VOYAGE_API_KEY)
PARAMS=(
  LANGGRAPH_INTAKE_MODEL=claude-sonnet-5-5
  LANGGRAPH_PLANNING_MODEL=claude-sonnet-5-5
  PARLANT_INTAKE_EFFORT=high
  PARLANT_PLANNING_EFFORT=high
  SEARCH_DAILY_LIMIT=100
)

usage() {
  cat >&2 <<EOF
Usage: $0 <command>
  create          Create the secret ${SECRET_ID} and the SSM parameters under ${PREFIX}
  update KEY...   Set secret keys or SSM parameters, keeping everything else
  show            List the keys (secret values shown only as set/empty) and parameters
  delete          Delete the secret and the parameters (asks for confirmation)
Profile: AWS_PROFILE=${AWS_PROFILE}, region ${AWS_REGION}.
EOF
  exit 2
}

TMP="$(mktemp -d)"
trap 'rm -rf "${TMP}"' EXIT
chmod 700 "${TMP}"

is_secret_key() { [[ " ${SECRET_KEYS[*]} " == *" $1 "* ]]; }
param_default() {
  local p
  for p in "${PARAMS[@]}"; do
    [[ "${p%%=*}" == "$1" ]] && { echo "${p#*=}"; return 0; }
  done
  return 1
}
param_names() { local p; for p in "${PARAMS[@]}"; do echo "${p%%=*}"; done; }

secret_exists() { aws secretsmanager describe-secret --secret-id "${SECRET_ID}" >/dev/null 2>&1; }

fetch_secret() {
  aws secretsmanager get-secret-value --secret-id "${SECRET_ID}" \
    --query SecretString --output text > "${TMP}/current.json"
}

prompt_hidden() {
  local value
  printf '%s: ' "$1" >&2
  IFS= read -rs value || true
  printf '\n' >&2
  printf '%s\n%s\n' "$1" "${value}" >> "${TMP}/pairs"
}

merge_pairs() {
  python3 -c '
import json, sys
base = json.load(open(sys.argv[1])) if sys.argv[1] else {}
lines = sys.stdin.read().split("\n")
for i in range(0, len(lines) - 1, 2):
    base[lines[i]] = lines[i + 1]
for key in sys.argv[2:]:
    base.setdefault(key, "")
print(json.dumps(base))
' "$1" "${SECRET_KEYS[@]}" < "${TMP}/pairs" > "${TMP}/secret.json"
}

put_param() {
  aws ssm put-parameter --name "${PREFIX}$1" --value "$2" --type String --overwrite >/dev/null
}

param_exists() { aws ssm get-parameter --name "${PREFIX}$1" >/dev/null 2>&1; }

cmd_create() {
  if secret_exists; then
    echo "${SECRET_ID} already exists. Use: $0 update KEY..." >&2
    exit 1
  fi
  echo "Values are hidden as you type. ANTHROPIC_API_KEY is required; leave the others blank if you have none." >&2
  : > "${TMP}/pairs"
  local key
  for key in "${SECRET_KEYS[@]}"; do prompt_hidden "${key}"; done
  if [[ "$(sed -n 2p "${TMP}/pairs")" == "" ]]; then
    echo "ANTHROPIC_API_KEY is required." >&2
    exit 1
  fi
  merge_pairs ""
  aws secretsmanager create-secret --name "${SECRET_ID}" \
    --secret-string "file://${TMP}/secret.json" >/dev/null
  echo "Created ${SECRET_ID}." >&2
  local name
  for name in $(param_names); do
    if param_exists "${name}"; then
      echo "Kept ${PREFIX}${name} (already set)." >&2
    else
      put_param "${name}" "$(param_default "${name}")"
      echo "Set ${PREFIX}${name}=$(param_default "${name}")." >&2
    fi
  done
}

cmd_update() {
  [[ $# -gt 0 ]] || usage
  local key secret_keys=() param_keys=()
  for key in "$@"; do
    if is_secret_key "${key}"; then
      secret_keys+=("${key}")
    elif param_default "${key}" >/dev/null; then
      param_keys+=("${key}")
    else
      echo "Unknown key ${key}. Secret keys: ${SECRET_KEYS[*]}. Parameters: $(param_names | tr '\n' ' ')" >&2
      exit 1
    fi
  done
  if [[ ${#secret_keys[@]} -gt 0 ]]; then
    fetch_secret
    : > "${TMP}/pairs"
    for key in "${secret_keys[@]}"; do prompt_hidden "${key}"; done
    if grep -qx '' < <(sed -n 'n;p' "${TMP}/pairs"); then
      echo "Empty value: nothing changed. To clear a key, edit the secret in the AWS console." >&2
      exit 1
    fi
    merge_pairs "${TMP}/current.json"
    aws secretsmanager put-secret-value --secret-id "${SECRET_ID}" \
      --secret-string "file://${TMP}/secret.json" >/dev/null
    echo "Updated ${secret_keys[*]} in ${SECRET_ID}." >&2
  fi
  local value
  for key in "${param_keys[@]+"${param_keys[@]}"}"; do
    printf '%s: ' "${key}" >&2
    IFS= read -r value || true
    if [[ -z "${value}" ]]; then
      echo "Empty value for ${key}: nothing changed." >&2
      exit 1
    fi
    put_param "${key}" "${value}"
    echo "Set ${PREFIX}${key}=${value}." >&2
  done
}

cmd_show() {
  echo "${SECRET_ID}:"
  if fetch_secret 2>/dev/null; then
    python3 -c '
import json, sys
d = json.load(open(sys.argv[1]))
for k in sys.argv[2:]:
    print("  %s: %s" % (k, "set" if d.get(k) else "empty"))
' "${TMP}/current.json" "${SECRET_KEYS[@]}"
  else
    echo "  (missing: run $0 create)"
  fi
  echo "${PREFIX}:"
  local name value
  for name in $(param_names); do
    value="$(aws ssm get-parameter --name "${PREFIX}${name}" --query Parameter.Value --output text 2>/dev/null)" || value="(missing)"
    echo "  ${name}: ${value}"
  done
}

cmd_delete() {
  local answer
  printf 'This deletes %s and every parameter under %s for the whole team.\nType %s to confirm: ' \
    "${SECRET_ID}" "${PREFIX}" "${APP}" >&2
  IFS= read -r answer || true
  if [[ "${answer}" != "${APP}" ]]; then
    echo "Aborted." >&2
    exit 1
  fi
  aws secretsmanager delete-secret --secret-id "${SECRET_ID}" --force-delete-without-recovery >/dev/null
  local names=()
  while IFS= read -r name; do names+=("${PREFIX}${name}"); done < <(param_names)
  aws ssm delete-parameters --names "${names[@]}" >/dev/null
  echo "Deleted ${SECRET_ID} and ${#names[@]} parameters." >&2
}

case "${1:-}" in
  create) cmd_create ;;
  update) shift; cmd_update "$@" ;;
  show) cmd_show ;;
  delete) cmd_delete ;;
  *) usage ;;
esac
