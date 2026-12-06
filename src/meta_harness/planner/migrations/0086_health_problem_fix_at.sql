-- Created by the meta-harness in run t-7a5b526a44d8:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

-- Where a setup problem is fixed (problems.py FIX_AT, service_problem version 4): `config:<kind>` for a console
-- settings page, `github_app`, or an https address outside Muxxy. NULL when the log call named none.
ALTER TABLE planner.health_problem ADD COLUMN IF NOT EXISTS fix_at text;
