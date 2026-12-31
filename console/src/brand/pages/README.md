# Camouflage page

The living skin (`../skin.ts`) wears `code.svg` and scrolls it through the octopus. It is an editor open on `RunTask.run`, the workflow that takes each of Muxxy's tasks to its pull request, in VS Code's dark colors.

`run-task.txt` is a snapshot of those lines from `src/meta_harness/run_service/workflows.py`, with their line numbers. It need not follow the code. `node scripts/build-camo.mjs` draws the picture from it.
