#!/usr/bin/env bash
# Secrets for the in-chart Inkeep (inkeep.server.enabled), and for the compose
# Inkeep stack through `make env`.
#
#   scripts/inkeep-secrets.sh generate
#       Prints freshly generated values as KEY=VALUE lines. The workspace Tiltfile
#       runs this once into the gitignored .tilt/inkeep-dev.env and reuses it, so
#       dev sessions and JWTs survive restarts.
set -euo pipefail

hex() { openssl rand -hex 32; }

generate() {
  local tmp
  tmp=$(mktemp -d)
  trap 'rm -rf "$tmp"' RETURN
  openssl genrsa -out "$tmp/priv.pem" 2048 2>/dev/null
  openssl rsa -in "$tmp/priv.pem" -pubout -out "$tmp/pub.pem" 2>/dev/null
  # Inkeep's password policy requires upper, lower, digit and special characters.
  echo "INKEEP_AGENTS_MANAGE_UI_USERNAME=${ADMIN_EMAIL:-admin@example.com}"
  echo "INKEEP_AGENTS_MANAGE_UI_PASSWORD=Ik-$(openssl rand -hex 16)!"
  echo "INKEEP_AGENTS_RUN_API_BYPASS_SECRET=$(hex)"
  echo "INKEEP_AGENTS_MANAGE_API_BYPASS_SECRET=$(hex)"
  echo "BETTER_AUTH_SECRET=$(hex)"
  echo "INKEEP_ANON_JWT_SECRET=$(hex)"
  # Signs the service tokens Inkeep's runtime uses (required in production).
  echo "INKEEP_AGENTS_JWT_SIGNING_SECRET=$(hex)"
  echo "SPICEDB_PRESHARED_KEY=$(hex)"
  echo "DOLTGRES_PASSWORD=$(hex)"
  echo "INKEEP_AGENTS_TEMP_JWT_PRIVATE_KEY=$(base64 -w0 <"$tmp/priv.pem")"
  echo "INKEEP_AGENTS_TEMP_JWT_PUBLIC_KEY=$(base64 -w0 <"$tmp/pub.pem")"
}

case "${1:-}" in
  generate) generate ;;
  *)
    echo "Usage: $0 generate" >&2
    exit 1
    ;;
esac
