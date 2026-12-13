-- What Muxxy understood in a spoken conversation (planner/talk_lines.py): one line for each tool call, and for
-- each reply with none, kept under the person who talked. A line holds none of the words: it says whether a
-- command was given an amount or words, never what they were. Its row rule lets each person read only their own
-- (row_rules.py).
CREATE TABLE IF NOT EXISTS planner.talk_line (
    id bigserial PRIMARY KEY,
    owner text NOT NULL,
    conversation uuid NOT NULL,
    at timestamptz NOT NULL DEFAULT now(),
    tool text NOT NULL DEFAULT '',
    command text NOT NULL DEFAULT '',
    label text NOT NULL DEFAULT '',
    about_kind text NOT NULL DEFAULT '',
    about_id text NOT NULL DEFAULT '',
    about_title text NOT NULL DEFAULT '',
    ended text NOT NULL,
    reason text NOT NULL DEFAULT '',
    has_amount boolean NOT NULL DEFAULT false,
    has_words boolean NOT NULL DEFAULT false,
    says text NOT NULL
);
CREATE INDEX IF NOT EXISTS talk_line_owner_at ON planner.talk_line (owner, at);
