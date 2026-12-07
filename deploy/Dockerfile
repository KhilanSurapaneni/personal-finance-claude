# One image for sync, mcp and api (CLAUDE.md §2 Phase 6a, §12).
# Build from the repo root:  docker build -f deploy/Dockerfile -t personal-finance .
# Multi-arch: linux/amd64 and linux/arm64 (VPS, mini PC, Raspberry Pi, Apple silicon).
#
# No secrets, .env or databases ever go into the image (.dockerignore); they are
# mounted at run time from the data folder.

# ---------------------------------------------------------------- dashboard build
FROM node:24-bookworm-slim AS web
WORKDIR /web
RUN corepack enable
COPY web/package.json web/pnpm-lock.yaml ./
RUN pnpm install --frozen-lockfile
COPY web/ ./
RUN pnpm build

# ---------------------------------------------------------------- python deps
FROM python:3.12-slim-bookworm AS deps
COPY --from=ghcr.io/astral-sh/uv:0.13.13 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

# ---------------------------------------------------------------- sops (secrets file)
FROM debian:bookworm-slim AS sops
ARG TARGETARCH
ARG SOPS_VERSION=3.13.3
ARG SOPS_SHA256_amd64=e5bec3346a873ae91d871550f3e698c1aad962aff462a080e40f25fde17fef6b
ARG SOPS_SHA256_arm64=53b0abacd38ef1b12a66d6c100956691b9cefce018d91f81e73ddf7438b94d77
ADD https://github.com/getsops/sops/releases/download/v${SOPS_VERSION}/sops-v${SOPS_VERSION}.linux.${TARGETARCH} /sops
RUN set -eu; \
    case "${TARGETARCH}" in \
      amd64) want="${SOPS_SHA256_amd64}" ;; \
      arm64) want="${SOPS_SHA256_arm64}" ;; \
      *) echo "unsupported architecture: ${TARGETARCH}" >&2; exit 1 ;; \
    esac; \
    echo "${want}  /sops" | sha256sum -c -; \
    chmod 0755 /sops

# ---------------------------------------------------------------- runtime
FROM python:3.12-slim-bookworm
LABEL org.opencontainers.image.title="personal-finance" \
      org.opencontainers.image.description="Single-user personal finance: Plaid sync, MCP server for Claude, dashboard" \
      org.opencontainers.image.licenses="see LICENSE"

RUN groupadd --system --gid 10001 finance \
 && useradd --system --uid 10001 --gid finance --home-dir /nonexistent --shell /usr/sbin/nologin finance

WORKDIR /app
COPY --from=deps /app/.venv /app/.venv
COPY --from=sops /sops /usr/local/bin/sops
COPY alembic.ini pyproject.toml ledger_rules.example.toml ./
COPY common/ common/
COPY db/ db/
COPY sync/ sync/
COPY mcp_server/ mcp_server/
COPY api/ api/
COPY --from=web /web/build web/build

ENV PATH="/app/.venv/bin:${PATH}" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    HOME=/tmp \
    FINANCE_IN_CONTAINER=1 \
    DATABASE_URL=sqlite:////data/finance.db

USER finance
# The data folder (database, backups, secrets file) is mounted here.
VOLUME ["/data"]
CMD ["python", "-m", "sync.cli", "daemon"]
