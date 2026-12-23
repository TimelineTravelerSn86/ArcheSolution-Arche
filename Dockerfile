# syntax=docker/dockerfile:1
#
# Nix Studio as one container: the API on port 8000, its data in /data (a volume).
#   docker build -t nixstudio .
#   docker run -p 8000:8000 -v nixstudio-data:/data nixstudio
# See docs/deploy.md for the settings, TLS, backups and what this image does not contain.

# ---- build: resolve the locked dependencies into a virtual environment ----------------------
FROM python:3.14-slim AS build
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
RUN pip install --no-cache-dir uv
WORKDIR /app
# the dependencies first, so this layer is rebuilt only when pyproject.toml or uv.lock change
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project --no-editable
COPY src ./src
RUN uv sync --locked --no-dev --no-editable

# ---- run: only the environment, the settings file and a user that owns nothing else ----------
FROM python:3.14-slim
# bubblewrap confines bash cells (only used when they are switched on; see docs/deploy.md)
RUN apt-get update \
    && apt-get install -y --no-install-recommends bubblewrap \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --system --uid 10001 --home-dir /nonexistent --shell /usr/sbin/nologin arche \
    && mkdir /data && chown arche /data
WORKDIR /app
COPY --from=build /app/.venv /app/.venv
COPY arche.toml ./
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    ARCHE_SETTINGS_CONFIG_FILE=/app/arche.toml \
    ARCHE_DB_PATH=/data/arche.sqlite3 \
    ARCHE_LOG_FORMAT=json
USER arche
VOLUME /data
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD ["python", "-c", "import urllib.request as u; u.urlopen('http://127.0.0.1:8000/health/live', timeout=3)"]
# One process on purpose: terminal sessions and rate-limit counters live in its memory
# (docs/deploy.md). Do not add --workers.
CMD ["uvicorn", "nixstudio.app:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000"]
