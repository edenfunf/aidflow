# Exact Python patch release on Debian 13 (trixie), pinned by tag and by the
# multi-arch index digest so every build starts from the same reviewed base.
# Bump both together: docker buildx imagetools inspect python:<new tag>
# Python must stay >= 3.11 (fastapi, starlette, pillow and others require it).
FROM python:3.11.18-slim-trixie@sha256:7032841967d07aa3353905945dc186901c89b6b319c61425f4439f677a4a8a34

# UVICORN_SERVER_HEADER=false: no "Server: uvicorn" banner whichever way the
# server is started in this image (the CMD below also passes the flag).
# MALLOC_*_THRESHOLD_: fixed values, so that the memory of a decoded photo goes
# back to the operating system instead of staying in one malloc arena per worker
# thread (app/core/memory.py explains, and sets the same for other start-ups).
# ENVIRONMENT=production: a container started from this image without the
# variable runs with every startup check on (the application default is the
# same; it is spelled out here so `docker inspect` shows it). Local development
# sets ENVIRONMENT=development through docker-compose.yml.
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUTF8=1 \
    UVICORN_SERVER_HEADER=false \
    MALLOC_MMAP_THRESHOLD_=1048576 \
    MALLOC_TRIM_THRESHOLD_=1048576 \
    ENVIRONMENT=production

WORKDIR /app

# pip, setuptools and wheel are build tools: the running API never calls them,
# so they are removed once the dependencies are in, instead of being kept up to
# date in an image that has no use for them. The wheels that ensurepip keeps for
# re-installing them go too.
# To run the tests against this image use scripts/api_tests.sh (repo root).
COPY requirements.lock .
RUN pip install --no-cache-dir --require-hashes --only-binary :all: -r requirements.lock \
    && pip uninstall -y setuptools wheel \
    && python -m pip uninstall -y pip \
    && rm -rf /usr/local/lib/python3.11/ensurepip/_bundled

# Run as a dedicated non-root user. The only writable location is the media
# store (citizen / agency photos), mounted as a volume in compose.
RUN useradd --create-home --shell /usr/sbin/nologin appuser \
    && mkdir -p /app/media \
    && chown -R appuser:appuser /app/media

COPY . .

# Debian security updates published after the base image was built. This sits
# after the code layer on purpose: every deploy that changes the code runs it
# again, so a cached layer cannot hold back a fix. The setuid / setgid bits of the
# base image's tools (su, mount, passwd …) go: nothing here may change identity.
RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get -y --no-install-recommends upgrade \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/* \
    && find / -xdev -perm /6000 -type f -exec chmod a-s {} +

USER appuser

EXPOSE 8000

# start-period covers `alembic upgrade head` at boot. The probe is a small
# standard-library script (no curl/wget in the image), exec form, no shell.
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 \
    CMD ["python", "/app/healthcheck.py"]

# Migrations are idempotent, so running them on every start is safe.
# PORT is honoured when the hosting platform sets it; defaults to 8000.
# --no-server-header: responses do not announce the server software.
CMD ["sh", "-c", "alembic upgrade head && uvicorn main:app --host 0.0.0.0 --port ${PORT:-8000} --no-server-header"]
