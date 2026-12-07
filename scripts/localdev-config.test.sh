#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."

WORK="$(mktemp -d)"
trap 'rm -rf "${WORK}"' EXIT
mkdir -p "${WORK}/bin"

cat > "${WORK}/bin/aws" <<'FAKE'
#!/usr/bin/env bash
set -euo pipefail
echo "$*" >> "${FAKE_STATE}/argv.log"
secret="${FAKE_STATE}/secret.json"
args=("$@")
arg() {
  local i
  for ((i = 0; i < ${#args[@]}; i++)); do
    if [[ "${args[i]}" == "$1" ]]; then echo "${args[i + 1]}"; return; fi
  done
}
case "$1 $2" in
  "secretsmanager describe-secret")
    [[ -f "${secret}" ]] || { echo "ResourceNotFoundException" >&2; exit 254; } ;;
  "secretsmanager get-secret-value")
    [[ -f "${secret}" ]] || { echo "ResourceNotFoundException" >&2; exit 254; }
    cat "${secret}" ;;
  "secretsmanager create-secret" | "secretsmanager put-secret-value")
    src="$(arg --secret-string)"
    cp "${src#file://}" "${secret}" ;;
  "secretsmanager delete-secret")
    rm -f "${secret}" ;;
  "ssm get-parameter")
    name="$(arg --name)"
    [[ -f "${FAKE_STATE}/ssm${name//\//_}" ]] || { echo "ParameterNotFound" >&2; exit 254; }
    cat "${FAKE_STATE}/ssm${name//\//_}" ;;
  "ssm put-parameter")
    name="$(arg --name)"
    arg --value > "${FAKE_STATE}/ssm${name//\//_}" ;;
  "ssm get-parameters-by-path") echo "" ;;
  "ssm delete-parameters") ;;
  *) echo "fake aws: unhandled $1 $2" >&2; exit 2 ;;
esac
FAKE
chmod +x "${WORK}/bin/aws"

FAILED=0
pass() { echo "ok   $1"; }
fail() { echo "FAIL $1"; FAILED=1; }

run() {
  local state="$1"; shift
  mkdir -p "${state}"
  PATH="${WORK}/bin:${PATH}" FAKE_STATE="${state}" AWS_PROFILE=test \
    bash scripts/localdev-config.sh "$@"
}

SECRET_VALUE="sk-ant-test-$(date +%s)-do-not-leak"

state="${WORK}/leak"
out="$(printf '%s\n\n\n' "${SECRET_VALUE}" | run "${state}" create 2>&1)" || fail "create exits 0"
out+="$(printf '%s\n' "${SECRET_VALUE}-2" | run "${state}" update ANTHROPIC_API_KEY 2>&1)" || fail "update exits 0"
out+="$(run "${state}" show 2>&1)" || fail "show exits 0"
if [[ ! -s "${state}/argv.log" ]] || grep -q "do-not-leak" <<<"${out}" || grep -q "do-not-leak" "${state}/argv.log"; then
  fail "secret value never reaches output or argv"
else
  pass "secret value never reaches output or argv"
fi

state="${WORK}/merge"
printf 'anthropic-value\ntavily-value\n\n' | run "${state}" create >/dev/null 2>&1
printf 'new-tavily\n' | run "${state}" update TAVILY_API_KEY >/dev/null 2>&1
merged="$(python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print(d["ANTHROPIC_API_KEY"], d["TAVILY_API_KEY"], repr(d["VOYAGE_API_KEY"]))' "${state}/secret.json")"
if [[ "${merged}" == "anthropic-value new-tavily ''" ]]; then
  pass "update keeps the other keys"
else
  fail "update keeps the other keys (got: ${merged})"
fi

state="${WORK}/empty"
printf 'keep-me\n\n\n' | run "${state}" create >/dev/null 2>&1
printf '\n' | run "${state}" update ANTHROPIC_API_KEY >/dev/null 2>&1 && fail "update with an empty value exits non-zero"
printf '\n' | run "${state}" update SEARCH_DAILY_LIMIT >/dev/null 2>&1 && fail "update with an empty parameter exits non-zero"
kept="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["ANTHROPIC_API_KEY"])' "${state}/secret.json")"
if [[ "${kept}" == "keep-me" ]]; then
  pass "update refuses an empty value and keeps the old one"
else
  fail "update refuses an empty value and keeps the old one (got: ${kept})"
fi

state="${WORK}/delete"
printf 'x\n\n\n' | run "${state}" create >/dev/null 2>&1
: > "${state}/argv.log"
printf 'nope\n' | run "${state}" delete >/dev/null 2>&1 && fail "delete with a wrong answer exits non-zero"
if grep -q "delete" "${state}/argv.log" || [[ ! -f "${state}/secret.json" ]]; then
  fail "wrong confirmation makes no delete call"
else
  pass "wrong confirmation makes no delete call"
fi

exit "${FAILED}"
