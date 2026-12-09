-- Which model provider keys each user has set (docs/technical-design.md, "Users"). The key itself is in the secret
-- store and nowhere else: this row holds its id there, its last four characters for the user to tell keys
-- apart, and when it was set.
CREATE TABLE IF NOT EXISTS planner.user_key (
    email text NOT NULL,
    provider text NOT NULL CHECK (provider IN ('anthropic', 'openai', 'google')),
    credential_ref text NOT NULL,
    hint text NOT NULL DEFAULT '',
    set_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (email, provider)
);
