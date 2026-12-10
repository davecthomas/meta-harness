-- Whether a System health problem still applies, as each sweep decides it (health/rules.py, applies), and why it
-- does not, as its card says it: "The GitHub App has the permission now", or "Not seen since December 5".
ALTER TABLE health_problem ADD COLUMN IF NOT EXISTS applies boolean NOT NULL DEFAULT true;
ALTER TABLE health_problem ADD COLUMN IF NOT EXISTS applies_reason text NOT NULL DEFAULT '';
