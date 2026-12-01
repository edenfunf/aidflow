#!/usr/bin/env bash
#
# AidFlow — load the 南投縣豪雨 demo scenario through the real pipeline.
#
# Usage:   bash client/seed_demo.sh            # idempotent: no-op if present
#          FORCE=1 bash client/seed_demo.sh    # build a fresh demo platform
# Env:     API_BASE_URL (default http://localhost:8000; anything that is not
#                        this machine must be https://)
#          WEB_BASE_URL (default http://localhost:3000)
#          ADMIN_USERNAME / ADMIN_PASSWORD  — a 系統管理者 account (login).
#          Pass them in the environment (never as arguments); the password and
#          the session token are kept off every command line.

set -euo pipefail

API_BASE_URL="${API_BASE_URL:-http://localhost:8000}"
WEB_BASE_URL="${WEB_BASE_URL:-http://localhost:3000}"
FORCE="${FORCE:-0}"

# The administrator's password and the session token travel to this address:
# https only, except for an API on this machine. An "@" would make everything in
# front of it a user name (http://localhost:80@somewhere.else).
case "${API_BASE_URL}" in
  *@*) echo "ERROR: API_BASE_URL must not contain '@' (https://host[:port] only)" >&2; exit 1 ;;
  https://*) ;;
  http://localhost|http://localhost[:/]*|http://127.0.0.1|http://127.0.0.1[:/]*|http://\[::1\]|http://\[::1\][:/]*) ;;
  *) echo "ERROR: API_BASE_URL must be https:// (plain http is accepted for localhost only): ${API_BASE_URL}" >&2; exit 1 ;;
esac

if command -v python3 >/dev/null 2>&1; then PY=python3;
elif command -v python >/dev/null 2>&1; then PY=python;
else echo "ERROR: python not found" >&2; exit 1; fi

grep_field() {
  sed -n "s/.*\"$1\"[[:space:]]*:[[:space:]]*\"\([^\"]*\)\".*/\1/p" | head -n1
}

WORK_DIR="$(mktemp -d)"
chmod 700 "${WORK_DIR}"
trap 'rm -rf "${WORK_DIR}"' EXIT
BODY_FILE="${WORK_DIR}/response.json"
AUTH_FILE="${WORK_DIR}/auth-header"

# Secrets never appear on a command line (any local user can read the process
# list): the login body is built from the environment and sent on stdin, and
# the Authorization header is read by curl from a file only this user can read.
TOKEN=""
if [ -n "${ADMIN_USERNAME:-}" ]; then
  export ADMIN_USERNAME
  export ADMIN_PASSWORD="${ADMIN_PASSWORD:-}"
  TOKEN="$("${PY}" -c 'import json, os; print(json.dumps({"username": os.environ["ADMIN_USERNAME"], "password": os.environ["ADMIN_PASSWORD"]}))' \
    | curl -sS -X POST -H 'Content-Type: application/json' --data-binary @- "${API_BASE_URL}/v1/auth/login" \
    | "${PY}" -c 'import json, sys
try:
    body = json.load(sys.stdin)
except ValueError:
    body = {}
if not isinstance(body, dict):
    body = {}
user = body.get("user")
if isinstance(user, dict) and user.get("must_change_password"):
    sys.stderr.write("This account has to change its password first: sign in to the console once, change it, "
                     "then run this script again with the new password.\n")
    body = {}
print(body.get("token", ""))')"
  if [ -z "${TOKEN}" ]; then echo "login failed for ${ADMIN_USERNAME}" >&2; exit 1; fi
  ( umask 077; printf 'Authorization: Bearer %s\n' "${TOKEN}" > "${AUTH_FILE}" )
fi

echo "==> 1. Health check (${API_BASE_URL})"
curl -sS "${API_BASE_URL}/v1/health" >/dev/null && echo "    API OK"

echo "==> 2. Seed demo scenario (reports → clusters → cases → review → EMIC / community)"
QS=""
if [ "${FORCE}" = "1" ]; then QS="?force=true"; fi
if [ -n "${TOKEN}" ]; then
  CODE="$(curl -sS -o "${BODY_FILE}" -w '%{http_code}' -X POST -H "@${AUTH_FILE}" "${API_BASE_URL}/v1/demo/nantou${QS}")"
else
  CODE="$(curl -sS -o "${BODY_FILE}" -w '%{http_code}' -X POST "${API_BASE_URL}/v1/demo/nantou${QS}")"
fi
RESP="$(cat "${BODY_FILE}")"
echo "    ${RESP}"
if [ "${CODE}" != "200" ]; then
  # 403: DEMO_MODE is off in .env (or the account must change its password first:
  # the body then says password_change_required). 409: the demo platform already holds reports that are
  # not demonstration data (or a LINE binding) — a forced re-seed never deletes those.
  echo "seeding failed (HTTP ${CODE})" >&2
  case "${CODE}:${RESP}" in
    403:*password_change_required*) echo "Sign in to the console once and change the password, then use the new one here." >&2 ;;
    403:*DEMO_MODE*) echo "Set DEMO_MODE=true in .env and restart the API (docker compose up -d api)." >&2 ;;
  esac
  exit 1
fi
SLUG="$(printf '%s' "${RESP}" | grep_field slug)"
PID="$(printf '%s' "${RESP}" | grep_field platform_id)"

cat <<EOF

============================================================
 Demo scenario ready: 南投縣豪雨災情（示範）

 Public Disaster Portal:
 ${WEB_BASE_URL}/p/${SLUG}

 Report form (mobile first):
 ${WEB_BASE_URL}/p/${SLUG}/report

 政府管理後台 (login required):
 ${WEB_BASE_URL}/console/platforms/${PID}

 Public API:
 ${API_BASE_URL}/v1/public/platforms/${SLUG}/situation
 ${API_BASE_URL}/v1/public/platforms/${SLUG}/map
 ${API_BASE_URL}/v1/public/platforms/${SLUG}/layers

 Swagger:
 ${API_BASE_URL}/docs
============================================================
EOF
