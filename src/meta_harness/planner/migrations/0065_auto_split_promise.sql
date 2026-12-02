-- Created by the meta-harness in run t-4b8ef952489a:run-1 on harness:pi-careful/claude:claude-opus-5-5.

-- When Muxxy first said it splits a held issue itself, for each of its tries (planner/auto_split.py): the
-- issue's Board card hides Split and Run anyway from then, and gives them back if no split came within 2 minutes.
CREATE TABLE IF NOT EXISTS planner.auto_split_promise (
    ref text NOT NULL,
    try integer NOT NULL,
    promised_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (ref, try)
);
