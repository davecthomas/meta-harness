-- What another model said of the security of a task's change (run_service/security_review.py). subject names
-- exactly what it read: a workflow change's digest, or a digest of a pull request's whole change. The first
-- verdict for a subject stands.

CREATE TABLE security_review (
    task_id text NOT NULL,
    subject text NOT NULL,
    passed boolean NOT NULL,
    summary text NOT NULL DEFAULT '',
    findings jsonb NOT NULL DEFAULT '[]',
    reviewer text NOT NULL,
    reviewed_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (task_id, subject)
);
