-- Which task may write a repo's AGENTS.md (run_service/guidance.py): add the file to a repo that has none, or the
-- rules Muxxy learned. The first coding run to need it claims the repo, and its task's runs keep the claim while the
-- task is open. Another task's run is not asked, so two pull requests never both write the file. Once the holding
-- task ends, merged or not, the next task to ask takes the claim over.

CREATE TABLE IF NOT EXISTS guidance_writer (
    repo text PRIMARY KEY,
    task_id text NOT NULL,
    run_id text NOT NULL,
    claimed_at timestamptz NOT NULL DEFAULT now()
);
