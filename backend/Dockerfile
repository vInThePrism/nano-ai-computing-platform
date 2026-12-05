# syntax=docker/dockerfile:1
# Backend image: multi-stage build following uv's official Docker guide
# (https://docs.astral.sh/uv/guides/integration/docker/).

FROM python:3.12-slim-bookworm AS build
# uv's guide copies the binary from ghcr.io/astral-sh/uv; installing it from PyPI
# instead avoids a hard dependency on ghcr.io (slow or blocked on some networks,
# e.g. in mainland China, where PyPI mirrors are easy to configure).
ARG PIP_INDEX_URL=https://pypi.org/simple
RUN pip install --no-cache-dir uv==0.11.32
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
# 1) dependencies only -> this layer is cached until uv.lock changes
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --no-install-project --extra controller
# 2) the project itself
COPY src ./src
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --extra controller --no-editable

FROM python:3.12-slim-bookworm
RUN useradd --uid 10001 --create-home app
COPY --from=build --chown=10001:10001 /app/.venv /app/.venv
ENV PATH=/app/.venv/bin:$PATH PYTHONUNBUFFERED=1 MINIAI_DB_PATH=/data/miniai.db
RUN mkdir /data && chown 10001:10001 /data
USER 10001
WORKDIR /app
EXPOSE 8000
HEALTHCHECK --interval=10s --timeout=3s CMD python -c "import urllib.request,sys; urllib.request.urlopen('http://127.0.0.1:8000/healthz')" || exit 1
CMD ["uvicorn", "miniai.api.app:app", "--host", "0.0.0.0", "--port", "8000"]
