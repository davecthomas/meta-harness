-- The invite email's words, as the sysadmin last saved them (planner/invite_email.py). One row at most: with
-- none, the email is the one Muxxy ships with.
CREATE TABLE IF NOT EXISTS planner.invite_email (
    one boolean PRIMARY KEY DEFAULT true CHECK (one),
    subject text NOT NULL,
    body text NOT NULL,
    saved_by text NOT NULL,
    saved_at timestamptz NOT NULL DEFAULT now()
);
