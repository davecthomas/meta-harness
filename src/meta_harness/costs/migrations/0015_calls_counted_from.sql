-- When the Costs page began to count Muxxy's own model calls from their rows in planner.model_spend
-- (costs/call_source.py). It has one row, set once: every harvest, and one that starts again from the first event, counts a
-- call saved before it from its event or its line in the HTTP Gateway's cost file, and a later one from its row.
CREATE TABLE calls_counted_from (
    only_row boolean PRIMARY KEY DEFAULT true CHECK (only_row),
    at timestamptz NOT NULL
);
