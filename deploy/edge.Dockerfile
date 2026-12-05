# The edge on Cloud Run: the console web app and the /v1 routing, behind Identity-Aware Proxy.
#
#   gcloud builds submit --config deploy/cloudbuild-edge.yaml .

FROM node:22.23.3-bookworm-slim@sha256:3ed98443660ff48413b5af19ecefce3b9d50845a901a43420d47cc63a9fddbe9 AS console
WORKDIR /console
COPY console/package.json console/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY console/ ./
# The console's tests import the cases they share with the Python tests (tests/*_cases.json), at ../../tests
# from /console/src, and the build type-checks them: a file left out fails the build, and so the deploy.
COPY tests/*_cases.json /tests/
RUN npm run build

FROM python:3.12.11-slim-bookworm@sha256:519591d6871b7bc437060736b9f7456b8731f1499a57e22e6c285135ae657bf7
COPY --from=ghcr.io/astral-sh/uv:0.12.5@sha256:e85be844203885286c60ffad8a858d48afb6c5a5c237ca0e67f12e74b8f174b1 /uv /usr/local/bin/uv
# git: uv installs ai-api-unified from its git repo.
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates && rm -rf /var/lib/apt/lists/*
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
