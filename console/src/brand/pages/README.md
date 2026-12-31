# Camouflage pages

The living skin (`../skin.ts`) wears these pages and scrolls them through the octopus, in the order of Muxxy's work. Each is a snapshot of this repository and need not follow it.

| Picture | Drawn from | What it shows |
|---|---|---|
| `prd.svg` | `prd.md` | Muxxy's own requirements, `docs/requirements.md` |
| `code.svg` | `run-task.txt` | `RunTask.run` in `src/meta_harness/run_service/workflows.py`, the workflow that takes each task to its pull request |
| `diff.svg` | `pull-request.diff` | Part of pull request 2216, which Muxxy wrote |
| `checks.svg` | `checks.txt` | That pull request's checks, its merge and its deploy, each with how long it took. It is drawn twice side by side, running and done, and its lines turn green one by one |

`node scripts/build-camo.mjs` draws them all.
