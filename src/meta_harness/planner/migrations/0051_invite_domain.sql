-- The email domains an admin may invite a user from. Muxxy is invitation only: an invite to an address at any
-- other domain is refused. An admin changes the list on the Users page.
CREATE TABLE IF NOT EXISTS planner.invite_domain (
    domain text PRIMARY KEY
);

INSERT INTO planner.invite_domain (domain) VALUES ('codeandtheory.com') ON CONFLICT DO NOTHING;
