-- Where a rule for a repo's AGENTS.md came from: learned from Muxxy's work in the repo, or one of Muxxy's standard
-- design and scope rules (config/skills/design-and-scope/rules.md), which every repo is offered once
-- (planner/lessons.py). A standard rule keeps its key from rules.md, so a reworded rule is the same rule: a repo
-- that took it out is never offered it again.
ALTER TABLE planner.repo_rule ADD COLUMN IF NOT EXISTS origin text NOT NULL DEFAULT 'learned';
ALTER TABLE planner.repo_rule ADD COLUMN IF NOT EXISTS rule_key text;
CREATE UNIQUE INDEX IF NOT EXISTS repo_rule_repo_key ON planner.repo_rule (repo, rule_key);
