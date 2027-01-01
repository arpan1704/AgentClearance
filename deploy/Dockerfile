# The hosted dashboard: `agentclearance-server` with the web UI built in. Render builds this image
# (render.yaml), and CI builds and smoke-tests the same file. Build from the repository root:
#   docker build -f deploy/Dockerfile -t agentclearance-dashboard .

# 1. The web UI. Its build writes into the Python package (src/agentclearance/dashboard/static).
FROM node:22-slim AS web
WORKDIR /repo/web
COPY web/package.json web/package-lock.json ./
RUN npm ci
COPY web/ ./
RUN npm run build

# 2. The server. Dependencies come from uv.lock, so the image runs the versions CI tested.
FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /app
COPY pyproject.toml uv.lock README.md LICENSE ./
RUN pip install uv \
    && uv export --frozen --extra server --no-dev --no-emit-project --no-hashes -o requirements.txt \
    && pip install -r requirements.txt
COPY src/ src/
# The demo project that `agentclearance init` copies out is part of the wheel (pyproject.toml,
# wheel force-include), so the build needs it too.
COPY agentclearance.yaml agentclearance.gemini.yaml ./
COPY policies/ policies/
COPY suites/ suites/
COPY examples/ examples/
COPY baselines/ baselines/
COPY --from=web /repo/src/agentclearance/dashboard/static/ src/agentclearance/dashboard/static/
RUN pip install --no-deps . \
    && useradd --create-home --uid 10001 app
# No root at run time: the server only needs to read its own files and reach the database.
USER app
EXPOSE 10000
# Migrations are idempotent, so every start applies any that are new, then serves. Render sets $PORT.
CMD ["sh", "-c", "agentclearance-server migrate && exec agentclearance-server serve --host 0.0.0.0 --port ${PORT:-10000}"]
