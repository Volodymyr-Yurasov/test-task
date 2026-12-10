# Fake PSP. Two stages share the base: `runtime` (compose service, no dev deps)
# and `test` (adds pytest; used by `make test-psp`).
FROM python:3.12-slim AS base
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    UV_PROJECT_ENVIRONMENT=/opt/venv UV_LINK_MODE=copy \
    PATH="/opt/venv/bin:$PATH"
RUN pip install --no-cache-dir uv
WORKDIR /app
COPY pyproject.toml uv.lock ./

FROM base AS test
RUN uv sync --frozen --no-install-project
COPY app ./app
COPY tests ./tests
CMD ["pytest", "-q"]

FROM base AS runtime
RUN uv sync --frozen --no-dev --no-install-project
COPY app ./app
EXPOSE 9000
# One worker on purpose: all state lives in process memory.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "9000", "--no-access-log"]
