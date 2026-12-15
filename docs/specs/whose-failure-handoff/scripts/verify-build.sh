#!/bin/bash
# Verifies a build's branch in its worktree: lint, types as CI counts them, replay, the console,
# then the whole suite. Run from the worktree's root. Writes one result line per step.
set -u
W="$PWD"
MAIN=/Users/davidthomas/code/davecthomas/meta-harness
B=$(mktemp -d docs/specs/whose-failure-handoff/base.XXXXXX)
echo "head: $(git rev-parse --short HEAD) on base $(git merge-base HEAD origin/main | cut -c1-8) (main is $(git rev-parse --short origin/main)); uncommitted files: $(git status --short | wc -l | tr -d ' ')"
echo "version files changed: $(git diff --name-only origin/main -- VERSION pyproject.toml src/meta_harness/__init__.py console/package.json uv.lock console/package-lock.json | wc -l | tr -d ' ')"
echo "== ruff"
uv run ruff check . 2>&1 | tail -1
uv run ruff format --check src tests 2>&1 | tail -1
echo "== types"
git worktree add --detach "$B/base" origin/main >/dev/null 2>&1
uvx pyright@1.1.407 "$B/base/src" --pythonpath .venv/bin/python --outputjson > "$B/base.json" 2>/dev/null || true
uvx pyright@1.1.407 src --pythonpath .venv/bin/python --outputjson > "$B/head.json" 2>/dev/null || true
python3 deploy/type_ratchet.py "$B/base.json" "$B/head.json" --strip "$B/base/" 2>&1 | tail -3
git worktree remove --force "$B/base" >/dev/null 2>&1; rm -rf "$B"
echo "== replay"
uv run pytest -q tests/run_service/test_replay.py 2>&1 | tail -1
echo "== console"
# The builder may have run npm ci here: then the packages are a real folder, and a link made onto it lands inside it.
LINKED=0
if [ ! -e "$W/console/node_modules" ]; then ln -s "$MAIN/console/node_modules" "$W/console/node_modules"; LINKED=1; fi
echo "console packages: $([ "$LINKED" = 1 ] && echo "linked from the main folder" || echo "the worktree's own")"
(cd "$W/console" && npm test 2>&1 | grep -E "Test Files|Tests |FAIL|Error" | head -12; npm run build 2>&1 | grep -E "built in|error|Error" | head -6)
if [ "$LINKED" = 1 ]; then rm -f "$W/console/node_modules"; fi
echo "console link left behind: $([ -L "$W/console/node_modules" ] && echo 1 || echo 0)"
echo "== python tests that read the console's source"
uv run pytest -q -m console_source 2>&1 | tail -1
echo "== whole suite"
uv run pytest -q -n auto 2>&1 | tail -6
echo "== tree after: $(git status --short | wc -l | tr -d ' ') uncommitted files"
git status --short | head -12
echo "done $(date '+%H:%M:%S %Z')"
