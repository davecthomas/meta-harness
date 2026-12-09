-- A user's own sign-in to a tracker (docs/technical-design.md, "Users"): the account they sign in as. The token itself
-- is in the secret store, as their model keys are: this row holds its id there and its last four characters.
CREATE TABLE IF NOT EXISTS planner.user_tracker (
    email text NOT NULL,
    tracker text NOT NULL CHECK (tracker IN ('jira')),
    account text NOT NULL,
    credential_ref text NOT NULL,
    hint text NOT NULL DEFAULT '',
    set_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (email, tracker)
);
