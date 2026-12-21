-- Every account Muxxy has signed in to a tracker with, by the tracker's id for it (trackers/accounts.py). A change
-- Muxxy made under an earlier sign-in stays Muxxy's own in an issue's history once the sign-in changes, as when a
-- deployment moves from a person's account to a service account (JiraTracker.editors).
CREATE TABLE IF NOT EXISTS planner.tracker_account (
    tracker TEXT NOT NULL,
    account_id TEXT NOT NULL,
    name TEXT NOT NULL DEFAULT '',
    person BOOLEAN NOT NULL DEFAULT TRUE,
    first_seen_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_seen_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (tracker, account_id)
);
