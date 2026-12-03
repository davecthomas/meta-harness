-- A user's TypeSafe key, which pays for Jev, the router's classifier, as their other keys pay for their models.
ALTER TABLE planner.user_key DROP CONSTRAINT IF EXISTS user_key_provider_check;
ALTER TABLE planner.user_key
    ADD CONSTRAINT user_key_provider_check CHECK (provider IN ('anthropic', 'openai', 'google', 'typesafe'));
