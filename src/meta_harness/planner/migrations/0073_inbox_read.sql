-- The Inbox's informing items each console user has read (VL-15207, docs/specs/system-health.md, Notifications).
-- An item that informs asks nothing, and leaves that user's Inbox once they open it. key is the item's key as
-- GET /v1/needs serves it in `informs`.
CREATE TABLE planner.inbox_read (
    operator text NOT NULL,
    key text NOT NULL,
    read_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (operator, key)
);
