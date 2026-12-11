# The edge on Cloud Run: the console web app and the /v1 routing, behind Identity-Aware Proxy.
#
#   gcloud builds submit --config deploy/cloudbuild-edge.yaml .

FROM ghcr.io/astral-sh/uv:0.12.24@sha256:3af4716e991d6956a41e573eab705d0ee08500cd829ed30293eb8472f372c65a AS uv

FROM node:22.24.0-bookworm-slim@sha256:bb1bfa8eeb0ecbb463fc52f1b689d147b73f53cc57ab6cf0d22eb27504e27070 AS console
WORKDIR /console
COPY console/package.json console/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY console/ ./
# The console's tests import the cases they share with the Python tests (tests/*_cases.json), at ../../tests
# from /console/src, and the build type-checks them: a file left out fails the build, and so the deploy.
COPY tests/*_cases.json /tests/
RUN npm run build

FROM python:3.12.16-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64
COPY --from=uv /uv /usr/local/bin/uv
# git: uv installs ai-api-unified from its git repo. The upgrade adds Debian's security fixes released since the
# base image was built.
RUN apt-get update && apt-get upgrade -y && apt-get install -y --no-install-recommends git ca-certificates \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY pyproject.toml uv.lock ./
COPY src ./src
COPY config ./config
RUN uv sync --frozen --no-dev
COPY --from=console /console/dist ./console/dist
# The commit's version, which the deploy works out from main's history: the image holds no history to read.
ARG MH_VERSION=
ENV PATH=/app/.venv/bin:$PATH \
    MH_VERSION=$MH_VERSION
# Run as a system user with a fixed UID and no login shell. It reads /app and writes nothing.
RUN groupadd --system --gid 10001 edge \
    && useradd --system --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin edge
USER 10001:10001
CMD ["sh", "-c", "exec mh edge serve --host 0.0.0.0 --port ${PORT:-8080}"]
