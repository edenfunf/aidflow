#!/usr/bin/env bash
#
# Export the live OpenAPI document from the running FastAPI service.
# The file is written pretty-printed (2 spaces, UTF-8) so a change to the
# contract shows up as a readable diff.
#
# Usage:   docker compose up -d api && bash client/export_openapi.sh
# Env:     API_BASE_URL (default http://localhost:8000)
# Note:    /openapi.json is only served when ENVIRONMENT is a development one.

set -euo pipefail

API_BASE_URL="${API_BASE_URL:-http://localhost:8000}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
OUT="${SCRIPT_DIR}/../openapi/openapi.json"

if command -v python3 >/dev/null 2>&1; then PY=python3;
elif command -v python >/dev/null 2>&1; then PY=python;
else echo "ERROR: python not found" >&2; exit 1; fi

mkdir -p "$(dirname "${OUT}")"
TMP="$(mktemp)"
trap 'rm -f "${TMP}"' EXIT

# -f: an error page (for example 404 outside development) must not replace the contract
curl -fsS "${API_BASE_URL}/openapi.json" -o "${TMP}"
"${PY}" - "${TMP}" "${OUT}" <<'PY'
import json
import sys

with open(sys.argv[1], encoding="utf-8") as source:
    document = json.load(source)
if "paths" not in document:
    sys.exit("not an OpenAPI document")
with open(sys.argv[2], "w", encoding="utf-8") as target:
    target.write(json.dumps(document, indent=2, ensure_ascii=False) + "\n")
PY
echo "OpenAPI exported to ${OUT}"
