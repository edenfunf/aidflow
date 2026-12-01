#!/usr/bin/env bash
#
# Run the backend test suite inside the running API container.
#
# The runtime image carries neither the tests (apps/api/.dockerignore) nor
# pip / pytest (apps/api/Dockerfile removes the build tools). This script
# copies the tests in, installs the pinned test tools into the container
# user's home directory with the standalone pip zipapp (checksum-verified),
# and runs pytest. Nothing is added to the image; a rebuilt container is
# clean again.
#
# Usage:   docker compose up -d --build db api && bash scripts/api_tests.sh [pytest args]
# Env:     API_CONTAINER   container name (default aidflow-api)

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CONTAINER="${API_CONTAINER:-aidflow-api}"

# Standalone pip, used only inside the test container. Bump both together.
PIP_PYZ_VERSION="26.3"
PIP_PYZ_SHA256="be510f6d23d345eeabdd3eec2599a3ca2df3cbc98c4afbe2631561ca12e744d7"

# Test tools come from requirements-dev.txt so the pins live in one place.
DEV_PINS="$(grep -E '^[A-Za-z0-9._-]+==[A-Za-z0-9.]+$' "${ROOT}/apps/api/requirements-dev.txt" | tr '\n' ' ')"
if [ -z "${DEV_PINS}" ]; then
  echo "ERROR: no pinned test tools found in apps/api/requirements-dev.txt" >&2
  exit 1
fi

if ! docker exec "${CONTAINER}" true 2>/dev/null; then
  echo "ERROR: container '${CONTAINER}' is not running (docker compose up -d --build db api)" >&2
  exit 1
fi

echo "==> copy tests into ${CONTAINER}"
docker exec -u root "${CONTAINER}" rm -rf /app/tests
docker cp "${ROOT}/apps/api/tests" "${CONTAINER}:/app/tests" >/dev/null
# developer scripts are not in the image either; their tests need the sources
docker exec -u root "${CONTAINER}" rm -rf /app/scripts
docker cp "${ROOT}/apps/api/scripts" "${CONTAINER}:/app/scripts" >/dev/null

# True when every pinned test tool is already installed in the container.
tools_present() {
  # shellcheck disable=SC2086  # DEV_PINS is a space-separated list of name==version
  docker exec -i "${CONTAINER}" python - ${DEV_PINS} <<'PY'
import sys
from importlib.metadata import PackageNotFoundError, version

for pin in sys.argv[1:]:
    name, _, wanted = pin.partition("==")
    try:
        if version(name) != wanted:
            sys.exit(1)
    except PackageNotFoundError:
        sys.exit(1)
PY
}

# Download the standalone pip into the container, verified against its checksum.
fetch_pip() {
  docker exec -i "${CONTAINER}" python - "${PIP_PYZ_VERSION}" "${PIP_PYZ_SHA256}" <<'PY'
import hashlib
import sys
import urllib.request

version, expected = sys.argv[1], sys.argv[2]
url = f"https://bootstrap.pypa.io/pip/zipapp/pip-{version}.pyz"
with urllib.request.urlopen(url, timeout=60) as response:  # fixed https URL
    data = response.read()
if hashlib.sha256(data).hexdigest() != expected:
    sys.exit(f"checksum mismatch for {url}")
with open("/tmp/pip.pyz", "wb") as handle:
    handle.write(data)
PY
}

if ! tools_present 2>/dev/null; then
  echo "==> install test tools (${DEV_PINS}) for the container user"
  fetch_pip
  # shellcheck disable=SC2086
  docker exec "${CONTAINER}" python /tmp/pip.pyz install -q --user --no-cache-dir \
    --disable-pip-version-check --no-warn-script-location ${DEV_PINS}
  docker exec "${CONTAINER}" rm -f /tmp/pip.pyz
fi

echo "==> pytest"
# DEMO_MODE=true: the demo-scenario tests need the demo endpoints.
# The image is read-only for the container user, so no pytest cache.
docker exec -e DEMO_MODE=true "${CONTAINER}" python -m pytest -q -p no:cacheprovider "$@"
