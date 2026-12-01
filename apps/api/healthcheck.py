"""Container health probe, run by the Dockerfile HEALTHCHECK.

Asks the API on the loopback interface for /v1/health and exits 0 only on
HTTP 200. Standard library only: the image has no curl or wget, and going
straight to 127.0.0.1 ignores any proxy configured in the environment.
"""
from __future__ import annotations

import http.client
import os
import sys
from contextlib import closing


def healthy(port: int, timeout: float = 4.0) -> bool:
    try:
        with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)) as connection:
            connection.request("GET", "/v1/health")
            return connection.getresponse().status == 200
    except (OSError, http.client.HTTPException):
        return False  # not listening yet, or not answering: unhealthy


if __name__ == "__main__":
    sys.exit(0 if healthy(int(os.environ.get("PORT", "8000"))) else 1)
