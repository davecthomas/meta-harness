-- Each item of a goal's What's left that someone started a goal from (planner/started_items.py). The item's own
-- record goes or changes once its goal starts: the new goal takes the issue from the ended one, and the planner's
-- suggestions are written again. So the item is kept here as it was shown. An item starts one goal: the key holds
-- that, whichever process saves the goal. Its row rule shows it to whoever may see the goal it is on (row_rules.py).
CREATE TABLE IF NOT EXISTS planner.started_item (
    -- The goal whose What's left the item is on.
    goal_id text NOT NULL REFERENCES planner.goal (id) ON DELETE CASCADE,
    -- A suggestion's step id, or an issue's ref.
    key text NOT NULL,
    -- step, follow_up or left_issue.
    kind text NOT NULL,
    title text NOT NULL DEFAULT '',
    reason text NOT NULL DEFAULT '',
    -- The rest of what its row showed: a suggestion's statement, repos and what done looks like, or what the
    -- record held of why an issue was left.
    shown jsonb NOT NULL DEFAULT '{}',
    started_goal text NOT NULL REFERENCES planner.goal (id) ON DELETE CASCADE,
    started_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (goal_id, key)
);
CREATE INDEX IF NOT EXISTS started_item_goal ON planner.started_item (started_goal);
