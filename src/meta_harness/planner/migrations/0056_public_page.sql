-- The privacy policy and the terms of service, as the sysadmin last saved each (planner/public_pages.py). A
-- page with no row is the one Muxxy ships with.
CREATE TABLE IF NOT EXISTS planner.public_page (
    name text PRIMARY KEY,
    body text NOT NULL,
    saved_by text NOT NULL,
    saved_at timestamptz NOT NULL DEFAULT now()
);
