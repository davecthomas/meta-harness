-- Which task may add an AGENTS.md to a repo that has none (run_service/guidance.py). The first coding run in such a
-- repo claims it, and its task's runs keep the claim. Another task's run is not asked, so two pull requests never
-- both create the file. A claim lapses after a day, for a task whose pull request never merged.

CREATE TABLE IF NOT EXISTS guidance_writer (
    repo text PRIMARY KEY,
    task_id text NOT NULL,
    run_id text NOT NULL,
    claimed_at timestamptz NOT NULL DEFAULT now()
);
