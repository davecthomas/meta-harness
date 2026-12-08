-- Where a rule for a repo's AGENTS.md came from: learned from Muxxy's work in the repo, or one of Muxxy's standard
-- design and scope rules (config/skills/design-and-scope/rules.md), which every repo is offered once
-- (planner/lessons.py).
ALTER TABLE planner.repo_rule ADD COLUMN IF NOT EXISTS origin text NOT NULL DEFAULT 'learned';
