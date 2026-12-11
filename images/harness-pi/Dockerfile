# The pi harness profile image: the harness server and pi, one container per run.
#
#   docker build -t harness-pi:dev images/harness-pi
#
# The container holds no model provider key. pi's model calls go to the HTTP
# Gateway at GATEWAY_URL with the run's grant key. The task's repo is mounted
# at /workspace.

FROM ghcr.io/astral-sh/uv:0.12.24@sha256:3af4716e991d6956a41e573eab705d0ee08500cd829ed30293eb8472f372c65a AS uv

FROM node:22.24.0-bookworm-slim@sha256:bb1bfa8eeb0ecbb463fc52f1b689d147b73f53cc57ab6cf0d22eb27504e27070

# git: pi's tools run git in the task repo's clone. ripgrep and fd-find: pi's
# grep and find tools use rg and fd (or fdfind), and the per-run sandbox's
# egress allowlist does not let pi download them. Debian names fd's program fdfind, so fd is linked to it:
# the profiles' bash allowlists name fd. jq: the allowlists name it, for reading JSON in a check. make and a C toolchain: a
# Python package with no wheel for this platform builds from source.
#
# The upgrade adds Debian's security fixes released since the base image was built. Dependabot offers a newer
# base each week (.github/dependabot.yml), and merging it rebuilds this image with the fixes out by then.
RUN apt-get update \
 && apt-get upgrade -y \
 && apt-get install -y --no-install-recommends git ca-certificates curl ripgrep fd-find jq make build-essential \
 && ln -s /usr/bin/fdfind /usr/local/bin/fd \
 && rm -rf /var/lib/apt/lists/*

# Node 22 ships npm 10, whose own packages have known flaws. npm 11 fixes most of them. Only npm's major version
# is pinned, so each build takes the newest npm 11.
RUN npm install -g npm@11 && npm cache clean --force && npm --version

# Python 3.12, uv and Poetry, so a run can install and test the Python repos it works on
# (ai-api-unified and ai-api-unified-http use Poetry, meta-harness uses uv). Each is in
# /opt and on PATH for any user, because the sandbox runs as the host's uid, not node.
# The pip that comes with this Python lacks its security fixes, so it is upgraded. Poetry's own packages are not
# pinned: each build takes the newest ones Poetry allows. --no-cache keeps uv's downloads out of the image.
COPY --from=uv /uv /uvx /usr/local/bin/
ENV UV_PYTHON_INSTALL_DIR=/opt/python \
    UV_TOOL_DIR=/opt/uv-tools \
    UV_TOOL_BIN_DIR=/usr/local/bin
RUN uv python install 3.12.15 \
 && ln -s "$(uv python find 3.12.15)" /usr/local/bin/python3.12 \
 && ln -s python3.12 /usr/local/bin/python3 \
 && ln -s python3 /usr/local/bin/python \
 && uv pip install --python 3.12.15 --system --break-system-packages --no-cache --upgrade pip \
 && uv tool install --no-cache --python 3.12.15 poetry==2.5.3 \
 && chmod -R a+rX /opt/python /opt/uv-tools \
 && python3 --version && python3 -m pip --version && poetry --version && uv --version

WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci --omit=dev && npm cache clean --force
COPY server ./server
COPY extension ./extension

# Inside the container pi's tools reach only /workspace on the host, so the
# server may offer pi's bash tool to a profile that names it.
#
# HOME, the caches and every virtualenv live under /tmp/home in the container,
# never in /workspace: a virtualenv in the workspace would land in the pull
# request, and the sandbox's uid has no home directory of its own.
ENV HOST=0.0.0.0 \
    PORT=8090 \
    WORKSPACE_DIR=/workspace \
    SESSION_DIR=/sessions \
    HARNESS_ALLOW_BASH=1 \
    HOME=/tmp/home \
    XDG_CACHE_HOME=/tmp/home/.cache \
    UV_CACHE_DIR=/tmp/home/.cache/uv \
    UV_PROJECT_ENVIRONMENT=/tmp/home/venvs/uv \
    UV_PYTHON_DOWNLOADS=never \
    POETRY_CACHE_DIR=/tmp/home/.cache/poetry \
    POETRY_VIRTUALENVS_IN_PROJECT=false \
    POETRY_VIRTUALENVS_PATH=/tmp/home/venvs/poetry \
    PIP_CACHE_DIR=/tmp/home/.cache/pip

RUN mkdir -p /workspace /sessions /tmp/home && chmod 0777 /workspace /sessions /tmp/home
# The harness server runs from a copy of node that can be executed but not read. The kernel marks a process
# started from an unreadable binary as not dumpable, so nothing else under its uid can open its memory or its
# /proc entries. The agent's shell commands run under that uid, and the server holds the run's token. The
# agent's own node stays the ordinary one.
RUN cp /usr/local/bin/node /usr/local/bin/node-server && chmod 0111 /usr/local/bin/node-server
USER node
EXPOSE 8090
CMD ["node-server", "server/main.ts"]
